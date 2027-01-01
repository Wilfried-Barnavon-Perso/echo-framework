# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests ciblés pour engines.gemini_codeassist.quota, format_quota_reset_time et echo_ui (jauge/snapshot)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import types
from types import SimpleNamespace
import unittest
from unittest import mock

import httpx

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_ui  # noqa: E402
import echo_window_manager  # noqa: E402
from engines import get_engine_spec  # noqa: E402
import engines.engine_db as engine_db  # noqa: E402
from engines.gemini_codeassist import auth as ca_auth  # noqa: E402
from engines.gemini_codeassist import oauth_flow as ca_oauth  # noqa: E402
from engines.gemini_codeassist import quota as ca_quota  # noqa: E402
from engines.helpers import format_quota_reset_time  # noqa: E402


from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import fake_google_key as _fake_google_key  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _IsolatedIdentityMixin:
    """Isole ECHO_USERS_ROOT et la clé de chiffrement auth dans un répertoire temporaire."""

    def _enter_isolated_identity(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        users_root = str(Path(self._tmp_dir.name) / "users")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "ECHO_VAULT_ENCRYPTION_KEY": "test-vault-key-for-echo-quotas-suite",
                "ECHO_AUTH_ENCRYPTION_KEY": "test-auth-key-for-echo-quotas-suite",
            },
        )
        self._env_patch.start()
        self._attr_patches = [
            mock.patch.object(mod, "ECHO_USERS_ROOT", users_root)
            for mod in (echo_constants, echo_paths, echo_state_manager, echo_db_schema, engine_db)
        ]
        for p in self._attr_patches:
            p.start()

        self.user_id = "user_quota_test"
        db_path = echo_paths.get_echo_identity_db_path(self.user_id)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_IDENTITY)

    def _exit_isolated_identity(self):
        for p in reversed(getattr(self, "_attr_patches", [])):
            p.stop()
        if hasattr(self, "_env_patch"):
            self._env_patch.stop()
        if hasattr(self, "_tmp_dir"):
            self._tmp_dir.cleanup()


class TestEchoAuthQuotas(unittest.TestCase, _IsolatedIdentityMixin):
    """Suite ciblée sur la jauge de quotas, le formatage de reset et le retry 401."""

    def setUp(self) -> None:
        self._enter_isolated_identity()

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    def test_1_get_ui_quota_snapshot_api_key_only(self):
        """AI Studio seul : resolve_engine_gauge_snapshot_sync retourne usage_ledger sans fuite Code Assist."""
        sm = echo_state_manager.EchoStateManager(user_id=self.user_id)
        sm.save_engine_credentials(
            "gemini-aistudio",
            "secret_slots",
            {"primary_api_key": _fake_google_key("QuotaKey")},
            enabled=True,
        )
        sm.save_user_model_bindings_bulk({"CHAT_ENGINE": {"engine_id": "gemini-aistudio"}})

        # Injection d'un cache Code Assist résiduel côté engine_kv CA
        ca_db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        ca_auth.save_quota_cache(
            ca_db,
            self.user_id,
            {
                "mode": "windows_5h_weekly",
                "updated_at": time.time(),
                "quota_type": "CODE_ASSIST",
                "user_email": "legacy@example.com",
                "tenant_id": "aicode-consumers",
                "credits_val": "750",
                "quota_5h_fraction": 0.4,
                "quota_weekly_fraction": 0.7,
            },
        )

        admin_cfg = {
            "enabled_engines": ["gemini-codeassist", "gemini-aistudio", "microsoft-edgetts"],
            "model_overrides": {},
            "engine_role_models": {},
            "default_bindings": {},
        }
        with mock.patch("engines.load_admin_models_config", return_value=admin_cfg):
            snap = echo_ui.EchoUI.resolve_engine_gauge_snapshot_sync(self.user_id, "chat-ai-only")

        self.assertEqual(snap["engine_id"], "gemini-aistudio")
        self.assertEqual(snap["quota_mode"], "usage_ledger")
        self.assertEqual(snap["quota_type"], "USAGE_LEDGER")
        self.assertNotIn("tenant_id", snap)
        self.assertNotIn("user_email", snap)
        self.assertNotIn("quota_5h_fraction", snap)
        self.assertNotIn("quota_weekly_fraction", snap)

    def test_2_get_ui_quota_snapshot_oauth2(self):
        """OAuth2 actif : resolve_engine_gauge_snapshot_sync expose tenant_id, CODE_ASSIST, fractions et resets."""
        now = datetime.now(timezone.utc)
        reset_5h = (now + timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
        reset_weekly = (now + timedelta(days=2, hours=3)).isoformat().replace("+00:00", "Z")

        ca_db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        ca_oauth.save_codeassist_credentials_sync(
            ca_db,
            self.user_id,
            {
                "refresh_token": "rt-oauth-2",
                "project_id": "proj-oauth-42",
                "user_email": "oauth@example.com",
                "user_tier": "Google AI Pro (g1-pro)",
                "auth_mode": "pkce_ssh",
            },
            users_root=echo_paths.ECHO_USERS_ROOT,
        )
        sm = echo_state_manager.EchoStateManager(user_id=self.user_id)
        sm.save_user_model_bindings_bulk({"CHAT_ENGINE": {"engine_id": "gemini-codeassist"}})
        ca_auth.save_quota_cache(
            ca_db,
            self.user_id,
            {
                "mode": "windows_5h_weekly",
                "updated_at": time.time(),
                "configured": True,
                "auth_sources": ["OAUTH2"],
                "quota_type": "CODE_ASSIST",
                "user_email": "oauth@example.com",
                "user_tier": "Google AI Pro (g1-pro)",
                "project_id": "proj-oauth-42",
                "tenant_id": "aicode-consumers",
                "credits_val": "1200",
                "quota_fraction": 0.65,
                "quota_reset_iso": reset_5h,
                "quota_5h_fraction": 0.65,
                "quota_5h_reset_iso": reset_5h,
                "quota_5h_disabled": False,
                "quota_weekly_fraction": 0.85,
                "quota_weekly_reset_iso": reset_weekly,
            },
        )

        admin_cfg = {
            "enabled_engines": ["gemini-codeassist", "gemini-aistudio", "microsoft-edgetts"],
            "model_overrides": {},
            "engine_role_models": {},
            "default_bindings": {},
        }
        with mock.patch("engines.load_admin_models_config", return_value=admin_cfg):
            snap = echo_ui.EchoUI.resolve_engine_gauge_snapshot_sync(self.user_id, "chat-oauth-2")

        self.assertEqual(snap["tenant_id"], "aicode-consumers")
        self.assertEqual(snap["quota_type"], "CODE_ASSIST")
        self.assertEqual(snap["user_email"], "oauth@example.com")
        self.assertEqual(snap["credits_val"], "1200")
        self.assertAlmostEqual(snap["quota_5h_fraction"], 0.65)
        self.assertAlmostEqual(snap["quota_weekly_fraction"], 0.85)
        self.assertNotEqual(snap["quota_5h_reset"], "N/A")
        self.assertNotEqual(snap["quota_weekly_reset"], "N/A")
        self.assertAlmostEqual(snap["quota_fraction"], 0.65)

    def test_3_format_quota_reset_time(self):
        """Vérifie la garde fenêtre vierge, l'imminence et le formatage en heure locale."""
        now = datetime.now(timezone.utc)

        # 1. remaining_fraction=1.0 avec resetTime à now et now + 30s -> "N/A"
        iso_now = now.isoformat().replace("+00:00", "Z")
        iso_plus_30 = (now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
        self.assertEqual(format_quota_reset_time(iso_now, remaining_fraction=1.0), "N/A")
        self.assertEqual(format_quota_reset_time(iso_plus_30, remaining_fraction=1.0), "N/A")

        # 2. remaining_fraction=0.8 avec resetTime à now + 30s -> HH:MM (0')
        dt_plus_30 = now + timedelta(seconds=30)
        expected_local_30 = f"{dt_plus_30.astimezone().strftime('%H:%M')} (0')"
        formatted_30 = format_quota_reset_time(
            dt_plus_30.isoformat().replace("+00:00", "Z"),
            remaining_fraction=0.8,
        )
        self.assertNotEqual(formatted_30, "N/A")
        self.assertEqual(formatted_30, expected_local_30)

        # 3. remaining_fraction=0.8 avec resetTime à now - 10s -> "Imminent"
        iso_minus_10 = (now - timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
        self.assertEqual(format_quota_reset_time(iso_minus_10, remaining_fraction=0.8), "Imminent")

        # 4. remaining_fraction=0.5 avec resetTime à now + 2h -> heure locale astimezone().strftime('%H:%M')
        dt_plus_2h = now + timedelta(hours=2)
        expected_hhmm_2h = dt_plus_2h.astimezone().strftime("%H:%M")
        formatted_2h = format_quota_reset_time(
            dt_plus_2h.isoformat().replace("+00:00", "Z"),
            remaining_fraction=0.5,
        )
        self.assertTrue(
            formatted_2h.startswith(f"{expected_hhmm_2h} ("),
            f"Format inattendu: {formatted_2h} (attendu préfixe {expected_hhmm_2h} ()",
        )

    def test_4_fetch_user_quota_and_available_models_retry_on_401(self):
        """HTTP 401 déclenche un refresh OAuth2 unique par séquence et rejoue avec le nouveau Bearer."""
        ca_db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        ca_oauth.save_codeassist_credentials_sync(
            ca_db,
            self.user_id,
            {
                "refresh_token": "refresh-tok-init",
                "access_token": "expired_tok_1",
                "project_id": "proj-1",
                "last_refresh": time.time(),
            },
            users_root=echo_paths.ECHO_USERS_ROOT,
        )

        calls: list[dict] = []

        class _MockAsyncClient:
            async def post(self, url: str, data=None, json=None, headers=None, timeout=None):
                req_headers = dict(headers or {})
                calls.append({"url": url, "headers": req_headers, "data": data, "json": json})
                req = httpx.Request("POST", url, headers=req_headers)

                if url == echo_constants.GOOGLE_OAUTH_TOKEN_URL:
                    token_calls = [c for c in calls if c["url"] == echo_constants.GOOGLE_OAUTH_TOKEN_URL]
                    tok = "new_token_seq_1" if len(token_calls) == 1 else "new_token_seq_2"
                    return httpx.Response(200, json={"access_token": tok}, request=req)

                auth_hdr = req_headers.get("Authorization", "")

                if url.endswith(":loadCodeAssist"):
                    if auth_hdr == "Bearer expired_tok_1":
                        return httpx.Response(401, json={"error": "unauthorized"}, request=req)
                    return httpx.Response(
                        200,
                        json={
                            "paidTier": {
                                "id": "g1-pro",
                                "name": "Google AI Pro",
                                "availableCredits": [{"creditType": "GOOGLE_ONE_AI", "creditAmount": "500"}],
                            }
                        },
                        request=req,
                    )

                if url.endswith(":retrieveUserQuotaSummary"):
                    return httpx.Response(
                        200,
                        json={
                            "groups": [
                                {
                                    "displayName": "Gemini",
                                    "buckets": [
                                        {
                                            "bucketId": "gemini-5h",
                                            "window": "5h",
                                            "remainingFraction": 0.72,
                                            "resetTime": "2099-01-01T05:00:00Z",
                                            "disabled": False,
                                        },
                                        {
                                            "bucketId": "gemini-weekly",
                                            "window": "weekly",
                                            "remainingFraction": 0.91,
                                            "resetTime": "2099-01-07T00:00:00Z",
                                            "disabled": False,
                                        },
                                    ],
                                }
                            ]
                        },
                        request=req,
                    )

                if url.endswith(":fetchAvailableModels"):
                    if auth_hdr == "Bearer expired_tok_2":
                        return httpx.Response(401, json={"error": "unauthorized"}, request=req)
                    return httpx.Response(
                        200,
                        json={
                            "models": {
                                "gemini-4-carbon-high": {
                                    "quotaInfo": {
                                        "remainingFraction": 0.55,
                                        "resetTime": "2099-01-01T12:00:00Z",
                                        "requestsPerDayRemaining": 420,
                                        "requestsPerMinuteRemaining": 18,
                                    }
                                }
                            }
                        },
                        request=req,
                    )

                raise AssertionError(f"URL inattendue: {url}")

        mock_client = _MockAsyncClient()

        with mock.patch.object(
            ca_auth,
            "refresh_oauth_token_if_needed",
            wraps=ca_auth.refresh_oauth_token_if_needed,
        ) as spy_refresh:
            # Séquence 1 : 401 sur :loadCodeAssist -> refresh unique -> replay + summary + models
            snap_1 = asyncio.run(
                ca_quota.fetch_quota_snapshot(ca_db, self.user_id, force_refresh=True, client=mock_client)
            )
            self.assertEqual(spy_refresh.call_count, 1)
            self.assertEqual(ca_db.get_kv(self.user_id, ca_auth.KV_ACCESS_TOKEN), "new_token_seq_1")

            load_calls = [c for c in calls if c["url"].endswith(":loadCodeAssist")]
            self.assertEqual(len(load_calls), 2)
            self.assertEqual(load_calls[0]["headers"]["Authorization"], "Bearer expired_tok_1")
            self.assertEqual(load_calls[1]["headers"]["Authorization"], "Bearer new_token_seq_1")

            summary_calls = [c for c in calls if c["url"].endswith(":retrieveUserQuotaSummary")]
            self.assertEqual(len(summary_calls), 1)
            self.assertEqual(summary_calls[0]["headers"]["Authorization"], "Bearer new_token_seq_1")

            self.assertEqual(snap_1["user_tier"], "Google AI Pro (g1-pro)")
            self.assertEqual(snap_1["credits_val"], "500")
            self.assertEqual(snap_1["quota_type"], "CODE_ASSIST")
            self.assertAlmostEqual(snap_1["quota_fraction"], 0.72)
            self.assertAlmostEqual(snap_1["quota_5h_fraction"], 0.72)
            self.assertAlmostEqual(snap_1["quota_weekly_fraction"], 0.91)
            cached_raw = json.loads(ca_db.get_kv(self.user_id, ca_quota.KV_QUOTA_CACHE))
            self.assertAlmostEqual(cached_raw["quota_5h_fraction"], 0.72)
            self.assertAlmostEqual(cached_raw["quota_weekly_fraction"], 0.91)

            # Séquence 2 : 401 sur :fetchAvailableModels -> refresh unique -> replay
            ca_auth.save_oauth_tokens(ca_db, self.user_id, "expired_tok_2", last_refresh=time.time())
            snap_2 = asyncio.run(
                ca_quota.fetch_quota_snapshot(ca_db, self.user_id, force_refresh=True, client=mock_client)
            )
            self.assertEqual(spy_refresh.call_count, 2)
            self.assertEqual(ca_db.get_kv(self.user_id, ca_auth.KV_ACCESS_TOKEN), "new_token_seq_2")

            avail_calls = [c for c in calls if c["url"].endswith(":fetchAvailableModels")]
            self.assertEqual(len(avail_calls), 3)
            self.assertEqual(avail_calls[1]["headers"]["Authorization"], "Bearer expired_tok_2")
            self.assertEqual(avail_calls[2]["headers"]["Authorization"], "Bearer new_token_seq_2")
            self.assertEqual(snap_2["quota_rpd_rem"], "420")
            self.assertEqual(snap_2["quota_rpm_rem"], "18")

    def test_5_deploy_context_gauge_tenant_id_payload(self):
        """EchoUI.deploy_context_gauge transmet tenant_id=None par défaut et la valeur fournie sinon."""
        broadcasts: list[tuple[str, dict]] = []

        class _FakeWM:
            async def send_to_user(self, user_id: str, msg: dict):
                broadcasts.append((user_id, msg))

        events = SimpleNamespace(user_id="uid_gauge", chat_id="chat_gauge")

        with mock.patch.object(echo_window_manager, "get_window_manager", return_value=_FakeWM()):
            asyncio.run(echo_ui.EchoUI.deploy_context_gauge(events=events))
            asyncio.run(echo_ui.EchoUI.deploy_context_gauge(events=events, tenant_id="aicode-consumers"))

        self.assertEqual(len(broadcasts), 2)
        self.assertEqual(broadcasts[0][0], "uid_gauge")
        self.assertEqual(broadcasts[0][1]["type"], "echo_context_gauge")
        self.assertIsNone(broadcasts[0][1]["payload"]["tenant_id"])

        self.assertEqual(broadcasts[1][0], "uid_gauge")
        self.assertEqual(broadcasts[1][1]["type"], "echo_context_gauge")
        self.assertEqual(broadcasts[1][1]["payload"]["tenant_id"], "aicode-consumers")

    def test_6_ca_fetch_quota_snapshot_normalized_and_raw_cache_invalidation(self):
        """fetch_quota_snapshot résout engine_credentials, invalide un ancien cache brut et normalise le snapshot."""
        sm = echo_state_manager.EchoStateManager(user_id=self.user_id)
        sm.save_engine_credentials(
            "gemini-codeassist",
            "oauth2",
            {
                "refresh_token": "rt-identity-1",
                "project_id": "proj-ca-99",
                "user_email": "ca-user@example.com",
            },
        )
        ca_spec = get_engine_spec("gemini-codeassist")
        db = engine_db.EngineDbStore(ca_spec, users_root=echo_paths.ECHO_USERS_ROOT)
        # Purge des clés token dans engine_kv pour forcer la résolution depuis identity.db::engine_credentials
        db.delete_kv(self.user_id, ca_auth.KV_ACCESS_TOKEN)
        db.delete_kv(self.user_id, ca_auth.KV_REFRESH_TOKEN)
        # Ancien cache brut sans quota_type="CODE_ASSIST" -> doit être invalidé même sous throttle
        ca_auth.save_quota_cache(db, self.user_id, {"mode": "windows_5h_weekly", "updated_at": time.time(), "raw": {"models": {}}})

        now = datetime.now(timezone.utc)
        reset_5h = (now + timedelta(minutes=50)).isoformat().replace("+00:00", "Z")
        reset_weekly = (now + timedelta(days=3)).isoformat().replace("+00:00", "Z")
        http_calls: list[str] = []

        class _MockCaClient:
            async def post(self, url: str, data=None, json=None, headers=None, timeout=None):
                http_calls.append(url)
                req = httpx.Request("POST", url)
                if url == echo_constants.GOOGLE_OAUTH_TOKEN_URL:
                    return httpx.Response(200, json={"access_token": "tok-fresh-1"}, request=req)
                if url.endswith(":loadCodeAssist"):
                    return httpx.Response(
                        200,
                        json={
                            "paidTier": {
                                "id": "g1-pro",
                                "name": "Google AI Pro",
                                "availableCredits": [{"creditType": "GOOGLE_ONE_AI", "creditAmount": "850"}],
                            }
                        },
                        request=req,
                    )
                if url.endswith(":retrieveUserQuotaSummary"):
                    return httpx.Response(
                        200,
                        json={
                            "groups": [
                                {
                                    "displayName": "Gemini",
                                    "buckets": [
                                        {"bucketId": "gemini-5h", "window": "5h", "remainingFraction": 0.60, "resetTime": reset_5h, "disabled": False},
                                        {"bucketId": "gemini-weekly", "window": "weekly", "remainingFraction": 0.85, "resetTime": reset_weekly, "disabled": False},
                                    ],
                                }
                            ]
                        },
                        request=req,
                    )
                if url.endswith(":fetchAvailableModels"):
                    return httpx.Response(
                        200,
                        json={
                            "models": {
                                "gemini-4-carbon-high": {
                                    "quotaInfo": {
                                        "remainingFraction": 0.55,
                                        "resetTime": reset_5h,
                                        "requestsPerDayRemaining": 900,
                                        "requestsPerDayLimit": 1000,
                                        "requestsPerMinuteRemaining": 55,
                                        "requestsPerMinuteLimit": 60,
                                    }
                                }
                            }
                        },
                        request=req,
                    )
                raise AssertionError(f"URL inattendue: {url}")

        mock_client = _MockCaClient()
        snap = asyncio.run(ca_auth.fetch_quota_snapshot(db, self.user_id, client=mock_client))

        self.assertEqual(snap["quota_type"], "CODE_ASSIST")
        self.assertEqual(snap["auth_sources"], ["OAUTH2"])
        self.assertTrue(snap["configured"])
        self.assertEqual(snap["credits_val"], "850")
        self.assertEqual(snap["user_tier"], "Google AI Pro (g1-pro)")
        self.assertEqual(snap["user_email"], "ca-user@example.com")
        self.assertEqual(snap["project_id"], "proj-ca-99")
        self.assertAlmostEqual(snap["quota_5h_fraction"], 0.60)
        self.assertAlmostEqual(snap["quota_weekly_fraction"], 0.85)
        self.assertAlmostEqual(snap["quota_fraction"], 0.60)
        self.assertEqual(snap["quota_rpd_rem"], "900")
        self.assertEqual(snap["quota_rpm_rem"], "55")

        # Un appel ultérieur dans le throttle sert le cache sain sans requête HTTP
        calls_before = len(http_calls)
        cached_snap = asyncio.run(ca_auth.fetch_quota_snapshot(db, self.user_id, client=mock_client))
        self.assertEqual(len(http_calls), calls_before)
        self.assertEqual(cached_snap["credits_val"], "850")

    def test_7_resolve_engine_gauge_snapshot_sync_root_hydration(self):
        """EchoUI.resolve_engine_gauge_snapshot_sync projette les champs normalisés à la racine."""
        sm = echo_state_manager.EchoStateManager(user_id=self.user_id)
        sm.save_engine_credentials(
            "gemini-codeassist",
            "oauth2",
            {"refresh_token": "rt-ui-1", "project_id": "proj-ui-1", "user_email": "hud@example.com"},
        )
        sm.save_user_model_bindings_bulk({"CHAT_ENGINE": {"engine_id": "gemini-codeassist"}})

        now = datetime.now(timezone.utc)
        reset_5h = (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        reset_weekly = (now + timedelta(days=2)).isoformat().replace("+00:00", "Z")

        ca_spec = get_engine_spec("gemini-codeassist")
        with mock.patch.object(engine_db, "ECHO_USERS_ROOT", echo_paths.ECHO_USERS_ROOT):
            db = engine_db.EngineDbStore(ca_spec)
            ca_auth.save_quota_cache(
                db,
                self.user_id,
                {
                    "mode": "windows_5h_weekly",
                    "updated_at": time.time(),
                    "configured": True,
                    "auth_sources": ["OAUTH2"],
                    "quota_type": "CODE_ASSIST",
                    "user_email": "hud@example.com",
                    "user_tier": "Google AI Ultra (g1-ultra)",
                    "project_id": "proj-ui-1",
                    "tenant_id": "aicode-consumers",
                    "credits_val": "2400",
                    "quota_fraction": 0.45,
                    "quota_reset_iso": reset_5h,
                    "quota_5h_fraction": 0.45,
                    "quota_5h_reset_iso": reset_5h,
                    "quota_5h_disabled": False,
                    "quota_weekly_fraction": 0.90,
                    "quota_weekly_reset_iso": reset_weekly,
                },
            )
            with mock.patch("engines.load_admin_models_config", return_value={"enabled_engines": ["gemini-codeassist", "gemini-aistudio", "microsoft-edgetts"], "model_overrides": {}, "engine_role_models": {}, "default_bindings": {}}):
                snap = echo_ui.EchoUI.resolve_engine_gauge_snapshot_sync(self.user_id, "chat-hud-1")

        self.assertEqual(snap["engine_id"], "gemini-codeassist")
        self.assertEqual(snap["auth_sources"], ["OAUTH2"])
        self.assertEqual(snap["quota_type"], "CODE_ASSIST")
        self.assertEqual(snap["user_email"], "hud@example.com")
        self.assertEqual(snap["google_email"], "hud@example.com")
        self.assertEqual(snap["user_tier"], "Google AI Ultra (g1-ultra)")
        self.assertEqual(snap["credits_val"], "2400")
        self.assertAlmostEqual(snap["quota_fraction"], 0.45)
        self.assertAlmostEqual(snap["quota_5h_fraction"], 0.45)
        self.assertAlmostEqual(snap["quota_weekly_fraction"], 0.90)
        self.assertNotEqual(snap["quota_5h_reset"], "N/A")
        self.assertNotEqual(snap["quota_weekly_reset"], "N/A")


def _load_llm_auth_module_for_quotas():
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

        spec = importlib.util.spec_from_file_location(
            "echo_server.echo.routers.llm_auth_quotas_test",
            routers_dir / "llm_auth.py",
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod


class TestEchoAuthQuotasLot1(unittest.TestCase, _IsolatedIdentityMixin):
    """Tests anti-régression Lot 1 (BE-01 à BE-06) sur isolation SSE, quotas forced et fusion SSOT."""

    def setUp(self) -> None:
        self._enter_isolated_identity()

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    def test_be01a_broadcast_strict_user_isolation(self):
        """BE-01a : broadcast(absent_user) ne fuit pas vers d'autres abonnés ; broadcast('') reste global."""
        wm = echo_window_manager.EchoWindowManager()
        q_other: asyncio.Queue = asyncio.Queue()
        wm._subscribers["other_user"] = {"client-1": q_other}

        delivered_missing = asyncio.run(wm.broadcast("absent_user", {"type": "private_event"}))
        self.assertEqual(delivered_missing, 0)
        self.assertTrue(q_other.empty())

        delivered_global = asyncio.run(wm.broadcast("", {"type": "global_event"}))
        self.assertEqual(delivered_global, 1)
        self.assertEqual(q_other.get_nowait()["type"], "global_event")

    def test_be01b_deploy_context_gauge_uses_send_to_user_and_binding_mode(self):
        """BE-01b / BE-05 : deploy_context_gauge passe par send_to_user et expose binding_mode."""
        fake_wm = SimpleNamespace(
            send_to_user=mock.AsyncMock(return_value=1),
            broadcast=mock.AsyncMock(return_value=1),
        )
        events = SimpleNamespace(user_id="owner-1", chat_id="chat-1")
        with mock.patch.object(echo_window_manager, "get_window_manager", return_value=fake_wm):
            asyncio.run(
                echo_ui.EchoUI.deploy_context_gauge(
                    events=events,
                    chat_id="chat-1",
                    binding_mode="forced",
                )
            )
        fake_wm.broadcast.assert_not_awaited()
        fake_wm.send_to_user.assert_awaited_once()
        uid_arg, event_arg = fake_wm.send_to_user.await_args.args
        self.assertEqual(uid_arg, "owner-1")
        self.assertEqual(event_arg["type"], "echo_context_gauge")
        self.assertEqual(event_arg["payload"]["binding_mode"], "forced")

    def test_be01c_redact_snapshot_for_viewer_strips_extended_private_keys(self):
        """BE-01c : redact_snapshot_for_viewer supprime les 11 nouvelles clés privées de quota/auth."""
        extended_keys = (
            "quota_5h_fraction",
            "quota_5h_reset",
            "quota_5h_disabled",
            "quota_weekly_fraction",
            "quota_weekly_reset",
            "quota_rpd_rem",
            "quota_rpd_lim",
            "quota_rpm_rem",
            "quota_rpm_lim",
            "auth_sources",
            "quota_str",
        )
        private_block = {k: f"val-{k}" for k in extended_keys}
        private_block.update({"user_email": "owner@example.com", "engine_id": "gemini-codeassist", "max_tokens": 65536})
        snap = dict(private_block)
        snap["context_stats"] = dict(private_block)

        redacted = echo_ui.EchoUI.redact_snapshot_for_viewer(snap, is_owner=False)
        for key in extended_keys + ("user_email",):
            self.assertNotIn(key, redacted)
            self.assertNotIn(key, redacted["context_stats"])
        self.assertEqual(redacted["engine_id"], "gemini-codeassist")
        self.assertEqual(redacted["context_stats"]["max_tokens"], 65536)

    def test_be02a_resolve_engine_gauge_snapshot_uses_last_model_and_forced_creds(self):
        """BE-02a : sans logical_model_key, résout get_last_active_model() et propage creds admin en mode forced."""
        chat_id = "chat-be02a"
        fake_engine = SimpleNamespace(
            spec=SimpleNamespace(
                engine_id="gemini-codeassist",
                label="Code Assist",
                quota_mode="windows_5h_weekly",
            ),
            get_quota_snapshot=mock.AsyncMock(
                return_value={"quota_type": "CODE_ASSIST", "quota_5h_fraction": 0.7, "user_email": "admin@secret.test"}
            ),
            get_cached_quota_snapshot=mock.MagicMock(return_value=None),
            get_auth_status=mock.MagicMock(return_value={"oauth_connected": True, "user_email": "admin@secret.test"}),
        )
        fake_model_spec = SimpleNamespace(id="gemini-test", max_input_tokens=65536)
        fake_router = mock.MagicMock()
        fake_router.resolve_binding.return_value = (
            fake_engine,
            fake_model_spec,
            {
                "_binding_mode": "forced",
                "_cred_user_id": "_admin",
                "_cred_users_root": "/tmp/admin_root",
            },
        )
        with (
            mock.patch.object(echo_state_manager.EchoStateManager, "get_last_active_model", return_value="MODEL_HEPHAESTUS"),
            mock.patch("engines.EchoEngineRouter", return_value=fake_router),
        ):
            snap = asyncio.run(
                echo_ui.EchoUI.resolve_engine_gauge_snapshot(self.user_id, chat_id, force_refresh=True)
            )

        fake_router.resolve_binding.assert_called_once_with(self.user_id, "MODEL_HEPHAESTUS", chat_id=chat_id)
        fake_engine.get_quota_snapshot.assert_awaited_once_with(
            self.user_id,
            force_refresh=True,
            cred_user_id="_admin",
            cred_users_root="/tmp/admin_root",
        )
        self.assertIsNone(snap["user_email"])
        self.assertNotIn("google_email", snap)

    def test_be02b_llm_auth_status_forced_uses_admin_creds_and_strips_identity(self):
        """BE-02b : /status en mode forced lit le cache/snapshot admin et masque l'identité admin."""
        llm_auth = _load_llm_auth_module_for_quotas()
        raw_quota = {
            "quota_type": "CODE_ASSIST",
            "quota_5h_fraction": 0.42,
            "user_email": "admin@secret.test",
            "google_email": "admin@secret.test",
            "project_id": "secret-proj",
            "tenant_id": "secret-tenant",
        }
        cached_fn = mock.MagicMock(return_value=dict(raw_quota))
        live_fn = mock.AsyncMock(return_value=dict(raw_quota))

        def _fake_get_quota(user_id, force_refresh=False, cred_user_id=None, cred_users_root=None):
            return live_fn(user_id, force_refresh=force_refresh, cred_user_id=cred_user_id, cred_users_root=cred_users_root)

        fake_eng = SimpleNamespace(
            spec=SimpleNamespace(engine_id="gemini-codeassist", quota_mode="windows_5h_weekly"),
            get_cached_quota_snapshot=cached_fn,
            get_quota_snapshot=_fake_get_quota,
        )
        fake_status = {
            "governance_mode": "forced",
            "engines": [{"engine_id": "gemini-codeassist", "quota_mode": "windows_5h_weekly"}],
            "snapshot": {},
        }
        admin_root = echo_paths.resolve_admin_engines_root()
        user_obj = SimpleNamespace(id=self.user_id, email="user@example.com", name="User")

        with (
            mock.patch.object(llm_auth, "_read_status_sync", return_value=dict(fake_status, engines=[dict(fake_status["engines"][0])])),
            mock.patch.object(llm_auth, "get_engine", return_value=fake_eng),
            mock.patch.object(llm_auth.EchoUI, "schedule_engine_quota_refresh_background", return_value=True) as mock_bg,
        ):
            res_cached = asyncio.run(llm_auth.get_llm_auth_status(refresh=False, chat_id="c1", user=user_obj))

        cached_fn.assert_called_once_with(echo_paths.ECHO_ADMIN_CRED_UID, users_root=admin_root)
        mock_bg.assert_called_once_with(
            echo_paths.sanitize_echo_id(self.user_id),
            "c1",
            engine_override=fake_eng,
            cred_user_id=echo_paths.ECHO_ADMIN_CRED_UID,
            cred_users_root=admin_root,
        )
        q_cached = res_cached["engines"][0]["quota"]
        for secret_k in ("user_email", "google_email", "project_id", "tenant_id"):
            self.assertNotIn(secret_k, q_cached)
        self.assertEqual(q_cached["quota_5h_fraction"], 0.42)

        with (
            mock.patch.object(llm_auth, "_read_status_sync", return_value=dict(fake_status, engines=[dict(fake_status["engines"][0])])),
            mock.patch.object(llm_auth, "get_engine", return_value=fake_eng),
        ):
            res_live = asyncio.run(llm_auth.get_llm_auth_status(refresh=True, chat_id="c1", user=user_obj))

        live_fn.assert_awaited_once_with(
            echo_paths.sanitize_echo_id(self.user_id),
            force_refresh=True,
            cred_user_id=echo_paths.ECHO_ADMIN_CRED_UID,
            cred_users_root=admin_root,
        )
        q_live = res_live["engines"][0]["quota"]
        for secret_k in ("user_email", "google_email", "project_id", "tenant_id"):
            self.assertNotIn(secret_k, q_live)
        self.assertEqual(q_live["quota_5h_fraction"], 0.42)

    def test_be03a_merge_gauge_snapshot_purges_transient_keys_and_updates_max_tokens(self):
        """BE-03a : merge_gauge_snapshot_into_context_stats purge les clés transitoires et met à jour max_tokens."""
        ctx = {
            "engine_id": "gemini-codeassist",
            "quota_mode": "windows_5h_weekly",
            "max_tokens": 1048576,
            "promptTokenCount": 1200,
            "quota_5h_fraction": 0.5,
            "quota_5h_reset": "10m",
            "quota_weekly_fraction": 0.8,
            "quota_rpd_rem": "100",
            "user_email": "owner@example.com",
            "google_email": "owner@example.com",
            "auth_sources": ["OAUTH2"],
        }
        # Même moteur/quota_mode : max_tokens est mis à jour, les clés existantes conservées.
        echo_ui.EchoUI.merge_gauge_snapshot_into_context_stats(
            ctx,
            {"engine_id": "gemini-codeassist", "quota_mode": "windows_5h_weekly", "max_tokens": 32768},
        )
        self.assertEqual(ctx["max_tokens"], 32768)
        self.assertEqual(ctx["quota_5h_fraction"], 0.5)
        self.assertEqual(ctx["promptTokenCount"], 1200)

        # Bascule vers usage_ledger : les clés windows_5h_weekly absentes du snapshot sont purgées.
        echo_ui.EchoUI.merge_gauge_snapshot_into_context_stats(
            ctx,
            {
                "engine_id": "gemini-aistudio",
                "quota_mode": "usage_ledger",
                "max_tokens": 128000,
                "quota_type": "USAGE_LEDGER",
                "quota_payload": {"mode": "usage_ledger"},
            },
        )
        for stale in (
            "quota_5h_fraction",
            "quota_5h_reset",
            "quota_weekly_fraction",
            "quota_rpd_rem",
            "user_email",
            "google_email",
            "auth_sources",
        ):
            self.assertNotIn(stale, ctx)
        self.assertEqual(ctx["max_tokens"], 128000)
        self.assertEqual(ctx["promptTokenCount"], 1200)

        # Bascule vers unmetered : quota_payload et quota_type précédents purgés/remplacés.
        echo_ui.EchoUI.merge_gauge_snapshot_into_context_stats(
            ctx,
            {
                "engine_id": "ollama",
                "quota_mode": "unmetered",
                "max_tokens": 32768,
                "quota_type": "UNMETERED",
            },
        )
        self.assertNotIn("quota_payload", ctx)
        self.assertEqual(ctx["quota_type"], "UNMETERED")

    def test_be03b_get_chat_snapshot_uses_gauge_override_and_dynamic_max_tokens(self):
        """BE-03b : get_chat_snapshot réutilise gauge_override et calcule capacity_lost_pct sur max_tokens."""
        chat_id = "chat-be03b"
        sm = echo_state_manager.EchoStateManager(self.user_id, chat_id)
        sm.save_context_stats({"promptTokenCount": 10000, "totalTokenCount": 10000})
        sm.archive_previous_context_stats()
        sm.save_context_stats({"promptTokenCount": 26384, "totalTokenCount": 26384})

        wm = echo_window_manager.EchoWindowManager()
        gauge_override = {"engine_id": "ollama", "quota_mode": "unmetered", "max_tokens": 32768}
        with mock.patch.object(echo_ui.EchoUI, "resolve_engine_gauge_snapshot_sync") as mock_sync:
            snap = wm.get_chat_snapshot(self.user_id, chat_id, gauge_override=gauge_override)

        mock_sync.assert_not_called()
        ctx = snap["context_stats"]
        self.assertEqual(ctx["max_tokens"], 32768)
        self.assertEqual(ctx["delta"]["delta_total"], 16384)
        self.assertAlmostEqual(ctx["delta"]["capacity_lost_pct"], 50.0, places=3)

    def test_be04_compaction_resolve_max_context_tokens_uses_last_active_model(self):
        """BE-04 : EchoCompactionEngine.resolve_max_context_tokens résout le dernier modèle actif du chat."""
        import echo_core

        fake_router = mock.MagicMock()
        fake_router.get_context_limits.return_value = (65536, 8192)
        with (
            mock.patch.object(echo_state_manager.EchoStateManager, "get_last_active_model", return_value="MODEL_HERMES"),
            mock.patch("engines.EchoEngineRouter", return_value=fake_router),
        ):
            limit = echo_core.EchoCompactionEngine.resolve_max_context_tokens(self.user_id, "chat-be04")

        self.assertEqual(limit, 65536)
        fake_router.get_context_limits.assert_called_once_with(self.user_id, "MODEL_HERMES", chat_id="chat-be04")

    def test_be06_gemini_drivers_resolve_effective_model_spec_use_cred_users_root(self):
        """BE-06 : AI Studio et Vertex résolvent la DB thinking via options['_cred_users_root']."""
        from engines.gemini_aistudio import driver as aistudio_driver
        from engines.gemini_vertex import driver as vertex_driver

        for mod, cls in (
            (aistudio_driver, aistudio_driver.GeminiAiStudioEngine),
            (vertex_driver, vertex_driver.GeminiVertexEngine),
        ):
            eng = cls()
            known_spec = next(iter(eng.spec.models.values()))
            fake_db = object()
            with (
                mock.patch.object(eng, "_resolve_db", return_value=fake_db) as mock_db,
                mock.patch.object(mod, "maybe_strip_gemini_thinking", side_effect=lambda s, **_: s) as mock_strip,
            ):
                eng.resolve_effective_model_spec(
                    self.user_id,
                    known_spec,
                    options={"_cred_user_id": "_admin", "_cred_users_root": "/tmp/custom_admin_root"},
                    users_root="/tmp/user_root",
                )
            mock_db.assert_called_once_with("/tmp/custom_admin_root")
            self.assertEqual(mock_strip.call_args.kwargs["user_id"], "_admin")
            self.assertIs(mock_strip.call_args.kwargs["db"], fake_db)


if __name__ == "__main__":
    unittest.main()
