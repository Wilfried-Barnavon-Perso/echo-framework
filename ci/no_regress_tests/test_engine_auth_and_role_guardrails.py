# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires encapsulation auth moteurs, migrations 012/013 et garde-fous de rôles."""

from __future__ import annotations

import ast
import base64
import importlib.util
import inspect
import json
import os
import sqlite3
import sys
import tempfile
import tokenize
import types
import unittest
from contextlib import closing
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import HTTPException
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import encrypt_legacy_auth_data as _encrypt_legacy_auth_data, fake_google_key as _fake_google_key  # noqa: E402
import echo_crypto  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import EchoEngineRouter, get_engine_spec, invalidate_admin_models_config_cache  # noqa: E402
from engines.base import BaseEngine  # noqa: E402
from engines.engine_db import EngineDbStore  # noqa: E402
from engines.gemini_codeassist.auth import resolve_oauth_providers, save_oauth_tokens  # noqa: E402
from engines.gemini_codeassist.constants import AGY_BASE_URLS  # noqa: E402
from engines.gemini_codeassist.quota import fetch_quota_snapshot  # noqa: E402
from engines.specs import AuthFieldSpec, AuthSchemaSpec, ConcurrencySpec, EngineSpec, ROLE_CHAT, ResilienceSpec  # noqa: E402
import echo_audio  # noqa: E402
from engines import EngineRoleUnavailableError, apply_admin_overrides_to_engine_dict, discover_engines, get_engine  # noqa: E402
from engines.specs import ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT, ROLE_TTS, ModelSpec  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


LLM_AUTH_PATH = BACKEND_DIR / "echo_server" / "echo" / "routers" / "llm_auth.py"


MIGRATION_012_PATH = LIBS_DIR / "migrations" / "012_canonicalize_engine_credentials.py"


MIGRATION_013_PATH = LIBS_DIR / "migrations" / "013_drop_legacy_auth_data.py"


OAUTH_FLOW_PATH = LIBS_DIR / "engines" / "gemini_codeassist" / "oauth_flow.py"


def _make_owui_stubs() -> dict[str, types.ModuleType]:
    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    http_utils_mod = types.ModuleType("echo_server.echo.http_utils")
    http_utils_mod.get_echo_verified_user = lambda: None
    http_utils_mod.resolve_api_lang = lambda request=None, user=None: "fr"
    runtime_mod = types.ModuleType("echo_server.echo.runtime")
    runtime_mod.ensure_echo_sys_path = lambda: None
    identity_mod = types.ModuleType("echo_server.echo.identity_bridge")
    identity_mod.ensure_user_identity_db = lambda user_id, email="", name="": echo_db_schema.ensure_db(
        echo_paths.get_echo_identity_db_path(echo_paths.sanitize_echo_id(user_id)),
        echo_db_schema.DB_KIND_IDENTITY,
    )
    routers_pkg = types.ModuleType("echo_server.echo.routers")
    routers_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo" / "routers")]
    stubs = {
        "open_webui": owui_pkg,
        "echo_server.echo": echo_pkg,
        "echo_server.echo.http_utils": http_utils_mod,
        "echo_server.echo.runtime": runtime_mod,
        "echo_server.echo.identity_bridge": identity_mod,
        "echo_server.echo.routers": routers_pkg,
    }
    helpers_mod = _load_module(
        "echo_server.echo.routers._engine_auth_helpers",
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "_engine_auth_helpers.py",
        stubs,
    )
    stubs["echo_server.echo.routers._engine_auth_helpers"] = helpers_mod
    return stubs


def _load_module(mod_name: str, file_path: Path, stubs: dict[str, types.ModuleType] | None = None) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs or {}):
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return mod


class TestEngineAuthEncapsulation(unittest.IsolatedAsyncioTestCase):
    """Couvre les 6 scénarios de validation du Lot 1."""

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

    def test_1_static_isolation_guards(self) -> None:
        """1. Garde-fou statique d'isolation dans llm_auth.py, EchoEngineRouter et EchoStateManager."""
        llm_auth_src = LLM_AUTH_PATH.read_text(encoding="utf-8")
        for forbidden in ("gemini-aistudio", "gemini-codeassist", "AuthService", "engines.gemini_"):
            self.assertNotIn(forbidden, llm_auth_src, f"Couplage interdit trouvé dans llm_auth.py : {forbidden}")

        router_src = inspect.getsource(EchoEngineRouter.has_active_credentials)
        for forbidden in ("gemini-aistudio", "gemini-codeassist"):
            self.assertNotIn(forbidden, router_src, f"Couplage interdit dans has_active_credentials : {forbidden}")

        sm_src = inspect.getsource(EchoStateManager.save_engine_credentials)
        self.assertNotIn("gemini-codeassist", sm_src, "Couplage interdit dans save_engine_credentials")

    async def test_2_base_engine_universal_contract(self) -> None:
        """2. Contrat BaseEngine universel (fusion partielle, masquage, suppression ciblée/totale)."""
        class DummyEngine(BaseEngine):
            pass

        spec = EngineSpec(
            engine_id="dummy-auth-engine",
            label="Dummy",
            short_name="Dummy",
            roles=frozenset({ROLE_CHAT}),
            models={},
            default_role_models={},
            auth_schema=AuthSchemaSpec(
                mode="secret_slots",
                fields=(
                    AuthFieldSpec("token_a", "k.a", secret=True, required=True),
                    AuthFieldSpec("token_b", "k.b", secret=True, required=False),
                ),
            ),
            concurrency=ConcurrencySpec(mode="parallel", max_inflight=1, min_spacing_ms=0),
            resilience=ResilienceSpec(max_retries=1, base_delay_sec=1.0, multiplier=1.0, max_wait_sec=2.0),
        )
        eng = DummyEngine(spec)
        uid = "u_dummy_1"
        users_root = str(self.users_root)
        echo_db_schema.ensure_db(echo_paths.get_echo_identity_db_path(uid), echo_db_schema.DB_KIND_IDENTITY)

        self.assertFalse(eng.has_active_credentials(uid, users_root=users_root))

        st1 = await eng.save_credentials(uid, {"token_a": "secret_1234567890"}, users_root=users_root)
        self.assertTrue(eng.has_active_credentials(uid, users_root=users_root))
        self.assertTrue(st1["fields"]["token_a"]["configured"])
        self.assertIn("••••", st1["fields"]["token_a"]["masked"])
        self.assertNotEqual(st1["fields"]["token_a"]["masked"], "secret_1234567890")
        self.assertFalse(st1["fields"]["token_b"]["configured"])

        # Fusion partielle : token_a doit rester configuré
        st2 = await eng.save_credentials(uid, {"token_b": "other_0987654321"}, users_root=users_root)
        self.assertTrue(st2["fields"]["token_a"]["configured"])
        self.assertTrue(st2["fields"]["token_b"]["configured"])

        # Suppression ciblée : token_b doit rester configuré
        st3 = await eng.delete_credentials(uid, field_key="token_a", users_root=users_root)
        self.assertFalse(st3["fields"]["token_a"]["configured"])
        self.assertTrue(st3["fields"]["token_b"]["configured"])

        # Suppression intégrale
        await eng.delete_credentials(uid, field_key=None, users_root=users_root)
        self.assertFalse(eng.has_active_credentials(uid, users_root=users_root))

    async def test_3_aistudio_validation_failure_raises_400(self) -> None:
        """3. Validation AI Studio rejetée retourne HTTP 400 via put_engine_credentials."""
        mod = _load_module("test_lot1_llm_auth_val", LLM_AUTH_PATH, _make_owui_stubs())
        user = SimpleNamespace(id="u_ai_val", email="ai@test.local", name="Tester")
        with patch("engines.gemini_aistudio.driver.validate_api_key", AsyncMock(return_value=(False, "HTTP 400: invalid"))):
            with self.assertRaises(HTTPException) as ctx:
                await mod.put_engine_credentials(
                    "gemini-aistudio",
                    mod.EngineCredentialsPayload(api_key=_fake_google_key("DummyVal"), slot="primary"),
                    request=None,
                    user=user,
                )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_4_legacy_routes_removed(self) -> None:
        """4. Les 4 routes legacy (/oauth/start, /oauth/cancel, /api-key, /api-key/{slot}) sont supprimées."""
        mod = _load_module("test_lot1_llm_auth_routes", LLM_AUTH_PATH, _make_owui_stubs())
        paths = {getattr(r, "path", "") for r in mod.router.routes}
        for legacy_path in ("/oauth/start", "/oauth/cancel", "/api-key", "/api-key/{slot}"):
            self.assertNotIn(legacy_path, paths, f"Route legacy toujours présente : {legacy_path}")

    async def test_5_oauth_ssot_and_endpoint_lock_auto_heal(self) -> None:
        """5. save_oauth_tokens sans refresh_token KV, resolve_oauth_providers AEAD+KV, endpoint_lock Auto-Heal."""
        uid = "u_ca_ssot"
        users_root = str(self.users_root)
        echo_db_schema.ensure_db(echo_paths.get_echo_identity_db_path(uid), echo_db_schema.DB_KIND_IDENTITY)
        ca_spec = get_engine_spec("gemini-codeassist")
        db = EngineDbStore(ca_spec, users_root=users_root)

        save_oauth_tokens(db, uid, "acc_tok", refresh_token="ref_tok")
        self.assertFalse(db.get_kv(uid, "oauth_refresh_token"))
        self.assertEqual(db.get_kv(uid, "oauth_access_token"), "acc_tok")

        sm = EchoStateManager(uid, db_root_dir=users_root)
        sm.save_engine_credentials("gemini-codeassist", "pkce_ssh", {"refresh_token": "aead_ref_tok", "project_id": "p-1"}, enabled=True)

        provs = resolve_oauth_providers(db, uid, users_root=users_root)
        self.assertEqual(len(provs), 1)
        self.assertEqual(provs[0]["refresh_token"], "aead_ref_tok")
        self.assertEqual(provs[0]["token"], "acc_tok")

        # Test lock / unlock bas niveau
        db.lock_endpoint_url(uid, 0, 15)
        self.assertEqual(db.pick_unlocked_endpoint_url(uid, len(AGY_BASE_URLS)), 1)
        db.unlock_endpoint_url(uid, 0)
        self.assertEqual(db.pick_unlocked_endpoint_url(uid, len(AGY_BASE_URLS)), 0)

        # fetch_quota_snapshot doit démarrer sur le miroir 1 quand endpoint_lock:0 est actif et déverrouiller sur HTTP 200
        db.lock_endpoint_url(uid, 0, 15)
        seen_urls: list[str] = []

        def _handler(req: httpx.Request) -> httpx.Response:
            seen_urls.append(str(req.url))
            if ":loadCodeAssist" in str(req.url):
                return httpx.Response(200, json={"currentTier": {"id": "pro", "name": "Pro"}})
            if ":retrieveUserQuotaSummary" in str(req.url):
                return httpx.Response(200, json={"groups": [{"buckets": [{"window": "5h", "remainingFraction": 0.8}]}]})
            return httpx.Response(200, json={"models": {}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            with patch.object(db, "unlock_endpoint_url", wraps=db.unlock_endpoint_url) as m_unlock:
                snap = await fetch_quota_snapshot(db, uid, force_refresh=True, client=client)

        self.assertEqual(snap.get("quota_type"), "CODE_ASSIST")
        self.assertTrue(seen_urls and seen_urls[0].startswith(AGY_BASE_URLS[1].rstrip("/")))
        m_unlock.assert_called_with(uid, 1)

    def test_6_migration_012_dry_run_apply_and_idempotency(self) -> None:
        """6. Migration 012 : dry_run sans écriture, canonisation AEAD + purges, idempotence."""
        uid = "u_mig_012"
        safe_uid = echo_paths.sanitize_echo_id(uid)
        users_root = str(self.users_root)
        id_db_path = echo_paths.get_echo_identity_db_path(safe_uid)
        echo_db_schema.ensure_db(id_db_path, echo_db_schema.DB_KIND_IDENTITY)

        canon_key = _fake_google_key("Canon12")
        legacy_key = _fake_google_key("Legacy12")
        ai_enc = echo_crypto.encrypt_engine_credentials(
            json.dumps({"api_key_primary": canon_key}), safe_uid, "gemini-aistudio"
        )
        ca_enc = echo_crypto.encrypt_engine_credentials(
            json.dumps({"project_id": "proj-1"}), safe_uid, "gemini-codeassist"
        )
        legacy_ai_enc = _encrypt_legacy_auth_data(legacy_key, safe_uid, "google_api_key")
        with closing(sqlite3.connect(id_db_path)) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS auth_data ("
                "key TEXT PRIMARY KEY NOT NULL, value TEXT, updated_at INTEGER NOT NULL DEFAULT 0)"
            )
            conn.execute(
                "INSERT INTO engine_credentials (engine_id, auth_mode, credentials_enc, enabled, updated_at) VALUES (?, ?, ?, 1, 1)",
                ("gemini-aistudio", "api_key", ai_enc),
            )
            conn.execute(
                "INSERT INTO engine_credentials (engine_id, auth_mode, credentials_enc, enabled, updated_at) VALUES (?, ?, ?, 1, 1)",
                ("gemini-codeassist", "oauth2", ca_enc),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO auth_data (key, value, updated_at) VALUES (?, ?, 1)",
                [
                    ("google_api_key", legacy_ai_enc),
                    ("google_oauth2_refresh_token", "1//legacy_rt"),
                    ("google_oauth2_access_token", "ya29.legacy_at"),
                ],
            )
            conn.commit()

        ca_db = EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=users_root)
        ca_db.set_kv(safe_uid, "oauth_refresh_token", "1//kv_ref_tok")

        m012 = _load_module("test_mig_012", MIGRATION_012_PATH)

        # dry_run=True : compteurs > 0 et zéro écriture disque
        rep_dry = m012.run(dry_run=True)
        self.assertTrue(rep_dry["dry_run"])
        self.assertGreater(rep_dry["credentials_canonicalized"], 0)
        self.assertGreater(rep_dry["kv_refresh_tokens_purged"], 0)
        self.assertGreater(rep_dry["legacy_auth_data_purged"], 0)
        self.assertGreater(rep_dry["roundtrip_verified"], 0)
        with closing(sqlite3.connect(id_db_path)) as conn:
            row_ai = conn.execute("SELECT auth_mode FROM engine_credentials WHERE engine_id = 'gemini-aistudio'").fetchone()
            cnt_ad = conn.execute("SELECT COUNT(*) FROM auth_data").fetchone()[0]
        self.assertEqual(row_ai[0], "api_key")
        self.assertEqual(cnt_ad, 3)
        self.assertEqual(ca_db.get_kv(safe_uid, "oauth_refresh_token"), "1//kv_ref_tok")

        # dry_run=False : canonisation + roundtrip + purges
        rep_run = m012.run(dry_run=False)
        self.assertEqual(rep_run["credentials_canonicalized"], 2)
        self.assertEqual(rep_run["roundtrip_verified"], 2)
        self.assertEqual(rep_run["kv_refresh_tokens_purged"], 1)
        self.assertEqual(rep_run["legacy_auth_data_purged"], 3)

        with closing(sqlite3.connect(id_db_path)) as conn:
            row_ai = conn.execute("SELECT auth_mode, credentials_enc FROM engine_credentials WHERE engine_id = 'gemini-aistudio'").fetchone()
            row_ca = conn.execute("SELECT auth_mode, credentials_enc FROM engine_credentials WHERE engine_id = 'gemini-codeassist'").fetchone()
            cnt_ad = conn.execute("SELECT COUNT(*) FROM auth_data").fetchone()[0]
        self.assertEqual(row_ai[0], "secret_slots")
        ai_dec = json.loads(echo_crypto.decrypt_engine_credentials(row_ai[1], safe_uid, "gemini-aistudio"))
        self.assertEqual(ai_dec, {"primary_api_key": canon_key})

        self.assertEqual(row_ca[0], "pkce_ssh")
        ca_dec = json.loads(echo_crypto.decrypt_engine_credentials(row_ca[1], safe_uid, "gemini-codeassist"))
        self.assertEqual(ca_dec["refresh_token"], "1//kv_ref_tok")
        self.assertEqual(ca_dec["project_id"], "proj-1")
        self.assertEqual(cnt_ad, 0)
        self.assertFalse(ca_db.get_kv(safe_uid, "oauth_refresh_token"))

        # Idempotence parfaite
        rep_idem = m012.run(dry_run=False)
        self.assertEqual(rep_idem["credentials_canonicalized"], 0)
        self.assertEqual(rep_idem["kv_refresh_tokens_purged"], 0)
        self.assertEqual(rep_idem["legacy_auth_data_purged"], 0)
        self.assertEqual(rep_idem["roundtrip_verified"], 0)

    def test_7_migration_013_drop_legacy_auth_data(self) -> None:
        """7. Migration 013 : dry_run non-destructif, canonisation sans écrasement, DROP auth_data, v5, idempotence."""
        uid = "u_mig_013"
        safe_uid = echo_paths.sanitize_echo_id(uid)
        id_db_path = echo_paths.get_echo_identity_db_path(safe_uid)
        echo_db_schema.ensure_db(id_db_path, echo_db_schema.DB_KIND_IDENTITY)

        existing_primary = _fake_google_key("KeepPrimary")
        legacy_primary = _fake_google_key("OldPrimary")
        legacy_secondary = _fake_google_key("NewSecond")
        ai_enc = echo_crypto.encrypt_engine_credentials(
            json.dumps({"primary_api_key": existing_primary}), safe_uid, "gemini-aistudio"
        )
        legacy_p_enc = _encrypt_legacy_auth_data(legacy_primary, safe_uid, "google_api_key")
        legacy_s_enc = _encrypt_legacy_auth_data(legacy_secondary, safe_uid, "google_api_key_secondary")
        legacy_rt_enc = _encrypt_legacy_auth_data("1//legacy_rt_013", safe_uid, "google_oauth2_refresh_token")

        with closing(sqlite3.connect(id_db_path)) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS auth_data ("
                "key TEXT PRIMARY KEY NOT NULL, value TEXT, updated_at INTEGER NOT NULL DEFAULT 0)"
            )
            conn.execute(
                "INSERT INTO engine_credentials (engine_id, auth_mode, credentials_enc, enabled, updated_at) "
                "VALUES (?, ?, ?, 1, 1)",
                ("gemini-aistudio", "secret_slots", ai_enc),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO auth_data (key, value, updated_at) VALUES (?, ?, 1)",
                [
                    ("google_api_key", legacy_p_enc),
                    ("google_api_key_secondary", legacy_s_enc),
                    ("google_oauth2_refresh_token", legacy_rt_enc),
                    ("google_project_id", "proj-013"),
                    ("google_user_email", "mig013@example.test"),
                ],
            )
            conn.execute("PRAGMA user_version = 4")
            conn.commit()

        m013 = _load_module("test_mig_013", MIGRATION_013_PATH)

        # dry_run=True : aucune mutation disque
        rep_dry = m013.run(dry_run=True)
        self.assertTrue(rep_dry["dry_run"])
        self.assertEqual(rep_dry["credentials_migrated"], 2)
        self.assertEqual(rep_dry["roundtrip_verified"], 2)
        self.assertEqual(rep_dry["auth_data_tables_dropped"], 1)
        self.assertEqual(rep_dry["legacy_rows_dropped"], 5)
        self.assertEqual(rep_dry["schema_versions_bumped"], 1)
        with closing(sqlite3.connect(id_db_path)) as conn:
            has_ad = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_data'").fetchone()
            self.assertIsNotNone(has_ad)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 4)

        # dry_run=False : canonisation sans écraser primary_api_key + DROP auth_data + user_version = 5
        rep_apply = m013.run(dry_run=False)
        self.assertFalse(rep_apply["dry_run"])
        self.assertEqual(rep_apply["credentials_migrated"], 2)
        self.assertEqual(rep_apply["roundtrip_verified"], 2)
        self.assertEqual(rep_apply["auth_data_tables_dropped"], 1)
        self.assertEqual(rep_apply["legacy_rows_dropped"], 5)
        self.assertEqual(rep_apply["schema_versions_bumped"], 1)

        with closing(sqlite3.connect(id_db_path)) as conn:
            has_ad = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_data'").fetchone()
            self.assertIsNone(has_ad)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
            row_ai = conn.execute(
                "SELECT auth_mode, credentials_enc FROM engine_credentials WHERE engine_id = 'gemini-aistudio'"
            ).fetchone()
            row_ca = conn.execute(
                "SELECT auth_mode, credentials_enc FROM engine_credentials WHERE engine_id = 'gemini-codeassist'"
            ).fetchone()

        self.assertEqual(row_ai[0], "secret_slots")
        ai_dec = json.loads(echo_crypto.decrypt_engine_credentials(row_ai[1], safe_uid, "gemini-aistudio"))
        self.assertEqual(ai_dec["primary_api_key"], existing_primary)
        self.assertEqual(ai_dec["secondary_api_key"], legacy_secondary)

        self.assertEqual(row_ca[0], "pkce_ssh")
        ca_dec = json.loads(echo_crypto.decrypt_engine_credentials(row_ca[1], safe_uid, "gemini-codeassist"))
        self.assertEqual(ca_dec["refresh_token"], "1//legacy_rt_013")
        self.assertEqual(ca_dec["project_id"], "proj-013")
        self.assertEqual(ca_dec["user_email"], "mig013@example.test")

        # Idempotence au 2e appel
        rep_idem = m013.run(dry_run=False)
        self.assertEqual(rep_idem["credentials_migrated"], 0)
        self.assertEqual(rep_idem["roundtrip_verified"], 0)
        self.assertEqual(rep_idem["auth_data_tables_dropped"], 0)
        self.assertEqual(rep_idem["legacy_rows_dropped"], 0)
        self.assertEqual(rep_idem["schema_versions_bumped"], 0)

    def test_8_oauth_flow_static_no_echo_auth_no_auth_data(self) -> None:
        """8. gemini_codeassist/oauth_flow.py n'importe ni echo_auth ni ne référence auth_data en code exécutable."""
        src = OAUTH_FLOW_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(OAUTH_FLOW_PATH))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("echo_auth", alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertNotIn("echo_auth", node.module or "")
        for tok in tokenize.generate_tokens(StringIO(src).readline):
            if tok.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING):
                continue
            self.assertNotIn("auth_data", tok.string)


class _DummyEngine(BaseEngine):
    """Moteur factice isolé pour tester le routage strict par rôle."""


def _make_chat_only_spec(engine_id: str = "chat-only") -> EngineSpec:
    return EngineSpec(
        engine_id=engine_id,
        label="Chat Only",
        short_name="ChatOnly",
        roles=frozenset({ROLE_CHAT}),
        models={
            "chat-fast": ModelSpec(id="chat-fast", label="Chat Fast", roles=frozenset({ROLE_CHAT})),
        },
        default_role_models={"MODEL_ZEPHYR": "chat-fast", "MODEL_APOLLO": "chat-fast"},
    )


def _make_chat_and_distill_spec(engine_id: str = "chat-distill") -> EngineSpec:
    return EngineSpec(
        engine_id=engine_id,
        label="Chat & Distill",
        short_name="ChatDistill",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        models={
            "chat-fast": ModelSpec(id="chat-fast", label="Chat Fast", roles=frozenset({ROLE_CHAT})),
            "distill-lite": ModelSpec(id="distill-lite", label="Distill Lite", roles=frozenset({ROLE_DISTILL})),
        },
        default_role_models={
            "MODEL_ZEPHYR": "chat-fast",
            "MODEL_APOLLO": "chat-fast",
            "MODEL_DIONYSOS": "distill-lite",
        },
    )


def _make_full_spec(engine_id: str = "full-eng") -> EngineSpec:
    return EngineSpec(
        engine_id=engine_id,
        label="Full Engine",
        short_name="FullEng",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT, ROLE_TTS}),
        models={
            "chat-fast": ModelSpec(id="chat-fast", label="Chat Fast", roles=frozenset({ROLE_CHAT})),
            "distill-lite": ModelSpec(id="distill-lite", label="Distill Lite", roles=frozenset({ROLE_DISTILL})),
            "img-gen": ModelSpec(id="img-gen", label="Img Gen", roles=frozenset({ROLE_IMAGE_GEN})),
            "stt-1": ModelSpec(id="stt-1", label="STT 1", roles=frozenset({ROLE_STT})),
            "tts-1": ModelSpec(id="tts-1", label="TTS 1", roles=frozenset({ROLE_TTS})),
        },
        default_role_models={
            "MODEL_ZEPHYR": "chat-fast",
            "MODEL_APOLLO": "chat-fast",
            "MODEL_DIONYSOS": "distill-lite",
            "MODEL_HEPHAESTUS": "img-gen",
            "MODEL_HERMES": "stt-1",
            "MODEL_PEITHO": "tts-1",
        },
    )


def _patch_registry(specs: dict[str, EngineSpec]):
    instances = {eid: _DummyEngine(spec) for eid, spec in specs.items()}
    return (
        mock.patch("engines.discover_engines", return_value=dict(specs)),
        mock.patch("engines.get_engine", side_effect=lambda eid: instances[eid]),
    )


def _load_visual_tool_module():
    path = REPO_ROOT / "12-owui-tools" / "universal_visual_generator.py"
    spec = importlib.util.spec_from_file_location("echo_test_visual_gen", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_llm_auth_module():
    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    http_utils = types.ModuleType("echo_server.echo.http_utils")
    http_utils.get_echo_verified_user = lambda: None
    http_utils.resolve_api_lang = lambda request=None, user=None: "fr"
    id_bridge = types.ModuleType("echo_server.echo.identity_bridge")
    id_bridge.ensure_user_identity_db = lambda *args, **kwargs: None
    runtime = types.ModuleType("echo_server.echo.runtime")
    runtime.ensure_echo_sys_path = lambda: None

    routers_pkg = types.ModuleType("echo_server.echo.routers")
    routers_dir = REPO_ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers"
    routers_pkg.__path__ = [str(routers_dir)]

    stubs = {
        "open_webui": owui_pkg,
        "echo_server.echo": echo_pkg,
        "echo_server.echo.http_utils": http_utils,
        "echo_server.echo.identity_bridge": id_bridge,
        "echo_server.echo.runtime": runtime,
        "echo_server.echo.routers": routers_pkg,
    }
    path = routers_dir / "llm_auth.py"
    with mock.patch.dict(sys.modules, stubs):
        h_spec = importlib.util.spec_from_file_location(
            "echo_server.echo.routers._engine_auth_helpers",
            routers_dir / "_engine_auth_helpers.py",
        )
        assert h_spec and h_spec.loader
        helpers_mod = importlib.util.module_from_spec(h_spec)
        sys.modules[h_spec.name] = helpers_mod
        h_spec.loader.exec_module(helpers_mod)
        stubs[h_spec.name] = helpers_mod

        spec = importlib.util.spec_from_file_location("echo_server.echo.routers.llm_auth_test", path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod


class _FakeUploadFile:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def read(self) -> bytes:
        return self._data


class _FakeRequest:
    def __init__(self, payload: dict | None = None, host: str = "127.0.0.1") -> None:
        self._payload = payload or {}
        self.headers: dict[str, str] = {"x-openwebui-user-id": "user-test-1"}
        self.cookies: dict[str, str] = {}
        self.client = types.SimpleNamespace(host=host)
        self.app = types.SimpleNamespace(state=types.SimpleNamespace(redis=None))

    async def json(self) -> dict:
        return dict(self._payload)


class TestEngineRoleGuardrails(unittest.TestCase):
    """Vérifie l'absence de repli cross-rôle et le repli contrôlé ROLE_DISTILL -> MODEL_ZEPHYR."""

    def test_missing_specialized_roles_raise_error(self) -> None:
        spec = _make_chat_only_spec()
        p_disc, p_get = _patch_registry({spec.engine_id: spec})
        admin_cfg = {"enabled_engines": [spec.engine_id], "model_overrides": {}, "engine_role_models": {}}
        router = EchoEngineRouter()
        with p_disc, p_get:
            for key, expected_role in (
                ("MODEL_HEPHAESTUS", ROLE_IMAGE_GEN),
                ("MODEL_HERMES", ROLE_STT),
                ("MODEL_PEITHO", ROLE_TTS),
            ):
                with self.subTest(key=key):
                    with self.assertRaises(EngineRoleUnavailableError) as ctx:
                        router.resolve_binding(
                            "u1",
                            key,
                            bindings_override={"CHAT_ENGINE": {"engine_id": spec.engine_id}},
                            admin_config_override=admin_cfg,
                        )
                    self.assertEqual(ctx.exception.logical_model_key, key)
                    self.assertEqual(ctx.exception.role, expected_role)
                    self.assertIsNone(ctx.exception.engine_id)

    def test_disabled_image_gen_model_raises_and_clears_effective_role_model(self) -> None:
        spec = _make_full_spec()
        p_disc, p_get = _patch_registry({spec.engine_id: spec})
        admin_cfg = {
            "enabled_engines": [spec.engine_id],
            "model_overrides": {spec.engine_id: {"img-gen": {"enabled": False}}},
            "engine_role_models": {},
        }
        router = EchoEngineRouter()
        with p_disc, p_get:
            with self.assertRaises(EngineRoleUnavailableError) as ctx:
                router.resolve_binding(
                    "u1",
                    "MODEL_HEPHAESTUS",
                    bindings_override={"CHAT_ENGINE": {"engine_id": spec.engine_id}},
                    admin_config_override=admin_cfg,
                )
        self.assertEqual(ctx.exception.logical_model_key, "MODEL_HEPHAESTUS")
        self.assertEqual(ctx.exception.role, ROLE_IMAGE_GEN)
        self.assertEqual(ctx.exception.engine_id, spec.engine_id)

        enriched = apply_admin_overrides_to_engine_dict(spec.to_public_dict(), admin_cfg)
        self.assertEqual(enriched["effective_role_models"]["MODEL_HEPHAESTUS"], "")

    def test_distill_absent_falls_back_to_zephyr_on_chat_engine(self) -> None:
        spec = _make_chat_only_spec()
        p_disc, p_get = _patch_registry({spec.engine_id: spec})
        admin_cfg = {"enabled_engines": [spec.engine_id], "model_overrides": {}, "engine_role_models": {}}
        with p_disc, p_get:
            eng, mspec, _ = EchoEngineRouter().resolve_binding(
                "u1",
                "MODEL_DIONYSOS",
                bindings_override={"CHAT_ENGINE": {"engine_id": spec.engine_id}},
                admin_config_override=admin_cfg,
            )
        self.assertEqual(eng.spec.engine_id, spec.engine_id)
        self.assertEqual(mspec.id, "chat-fast")
        self.assertIn(ROLE_CHAT, mspec.roles)

    def test_distill_disabled_falls_back_to_zephyr_on_chat_engine(self) -> None:
        spec = _make_chat_and_distill_spec()
        p_disc, p_get = _patch_registry({spec.engine_id: spec})
        admin_cfg = {
            "enabled_engines": [spec.engine_id],
            "model_overrides": {spec.engine_id: {"distill-lite": {"enabled": False}}},
            "engine_role_models": {},
        }
        with p_disc, p_get:
            eng, mspec, _ = EchoEngineRouter().resolve_binding(
                "u1",
                "MODEL_DIONYSOS",
                bindings_override={"CHAT_ENGINE": {"engine_id": spec.engine_id}},
                admin_config_override=admin_cfg,
            )
        self.assertEqual(eng.spec.engine_id, spec.engine_id)
        self.assertEqual(mspec.id, "chat-fast")
        self.assertIn(ROLE_CHAT, mspec.roles)

    def test_llm_auth_compute_effective_bindings_tolerates_missing_role(self) -> None:
        llm_auth = _load_llm_auth_module()
        spec = _make_chat_only_spec()
        p_disc, p_get = _patch_registry({spec.engine_id: spec})
        admin_cfg = {"enabled_engines": [spec.engine_id], "model_overrides": {}, "engine_role_models": {}}
        with p_disc, p_get:
            eff = llm_auth._compute_effective_bindings(
                "u1",
                None,
                {"CHAT_ENGINE": {"engine_id": spec.engine_id}},
                admin_cfg,
            )
        self.assertEqual(eff["CHAT_ENGINE"]["engine_id"], spec.engine_id)
        self.assertEqual(eff["MODEL_APOLLO"]["tech_model_id"], "chat-fast")
        self.assertEqual(eff["MODEL_DIONYSOS"]["tech_model_id"], "chat-fast")
        for missing_key in ("MODEL_HEPHAESTUS", "MODEL_HERMES", "MODEL_PEITHO"):
            self.assertEqual(eff[missing_key]["engine_id"], "")
            self.assertEqual(eff[missing_key]["tech_model_id"], "")
            self.assertEqual(eff[missing_key]["model_id"], "")
            self.assertEqual(eff[missing_key]["options"], {})
            self.assertFalse(eff[missing_key]["configured"])


class TestAudioAndVisualGuardrails(unittest.IsolatedAsyncioTestCase):
    """Vérifie les réponses HTTP audio et le court-circuit de generate_image."""

    async def test_transcriptions_returns_503_when_hermes_missing(self) -> None:
        req = _FakeRequest()
        upload = _FakeUploadFile(b"RIFF" + b"\x00" * 200)
        err = EngineRoleUnavailableError("MODEL_HERMES", ROLE_STT)
        with mock.patch.object(EchoEngineRouter, "transcribe_stt", new=mock.AsyncMock(side_effect=err)):
            resp = await echo_audio.transcribe_audio(req, file=upload, language=None)
        self.assertEqual(resp.status_code, 503)
        body = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(body.get("detail"))
        self.assertEqual(body["error"]["message"], body["detail"])
        self.assertEqual(body["error"]["type"], "model_not_configured")

    async def test_transcriptions_returns_200_empty_on_transient_error(self) -> None:
        req = _FakeRequest()
        upload = _FakeUploadFile(b"RIFF" + b"\x00" * 200)
        with mock.patch.object(EchoEngineRouter, "transcribe_stt", new=mock.AsyncMock(side_effect=RuntimeError("boom"))):
            resp = await echo_audio.transcribe_audio(req, file=upload, language=None)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.body.decode("utf-8")), {"text": ""})

    async def test_speech_returns_503_when_peitho_missing(self) -> None:
        req = _FakeRequest(payload={"input": "Bonjour ECHO"})
        err = EngineRoleUnavailableError("MODEL_PEITHO", ROLE_TTS)
        with mock.patch.object(EchoEngineRouter, "resolve_binding", side_effect=err):
            resp = await echo_audio.text_to_speech(req)
        self.assertEqual(resp.status_code, 503)
        body = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(body["error"]["type"], "model_not_configured")

    async def test_voices_returns_empty_list_when_peitho_missing(self) -> None:
        req = _FakeRequest()
        err = EngineRoleUnavailableError("MODEL_PEITHO", ROLE_TTS)
        with mock.patch.object(EchoEngineRouter, "list_tts_voices", new=mock.AsyncMock(side_effect=err)):
            resp = await echo_audio.list_audio_voices(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.body.decode("utf-8")), {"voices": []})

    async def test_models_omits_unavailable_role_and_keeps_available(self) -> None:
        req = _FakeRequest()
        discover_engines()
        tts_eng = get_engine("microsoft-edgetts")
        tts_spec = get_engine_spec("microsoft-edgetts").models[
            next(iter(get_engine_spec("microsoft-edgetts").models.keys()))
        ]

        def _fake_resolve(_user_id: str, key: str, **_kwargs):
            if key == "MODEL_HERMES":
                raise EngineRoleUnavailableError("MODEL_HERMES", ROLE_STT)
            return tts_eng, tts_spec, {}

        with mock.patch.object(EchoEngineRouter, "resolve_binding", side_effect=_fake_resolve):
            resp = await echo_audio.list_audio_models(req)
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(len(body["models"]), 1)
        self.assertEqual(body["models"][0]["logical_model"], "MODEL_PEITHO")
        self.assertEqual(body["models"][0]["type"], "tts")

    async def test_generate_image_aborts_before_io_when_hephaestus_missing(self) -> None:
        mod = _load_visual_tool_module()
        tool = mod.Tools()
        err = EngineRoleUnavailableError("MODEL_HEPHAESTUS", ROLE_IMAGE_GEN)
        with (
            mock.patch.object(mod, "get_subagent_meta", return_value={}),
            mock.patch.object(mod, "EchoStateManager") as mock_sm_cls,
            mock.patch.object(mod.EchoEngineRouter, "resolve_binding", side_effect=err),
            mock.patch.object(tool, "_load_reference_images", new=mock.AsyncMock()) as mock_load_refs,
            mock.patch.object(mod, "save_subagent_meta") as mock_save_meta,
        ):
            mock_sm = mock_sm_cls.return_value
            res = await tool.generate_image(
                prompt="Un schéma technique sobre",
                filename_no_ext="schema_test",
                __user__={"id": "u1"},
                __metadata__={"chat_id": "chat-1"},
            )
        self.assertEqual(res["status"]["status"], "error")
        self.assertEqual(res["status"]["error_code"], "model_not_configured")
        mock_load_refs.assert_not_awaited()
        mock_sm.save_thread_step.assert_not_called()
        mock_save_meta.assert_not_called()


if __name__ == "__main__":
    unittest.main()
