# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests ciblés pour engines.gemini_codeassist.quota, format_quota_reset_time et echo_ui (jauge/snapshot)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time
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


from _test_stubs import fake_google_key as _fake_google_key  # noqa: E402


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
            async def broadcast(self, user_id: str, msg: dict):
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


if __name__ == "__main__":
    unittest.main()
