# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests anti-régression moteur gemini-vertex
author: Wilfried BARNAVON
version: 6.66.0.2
description: Suite unitaire isolée couvrant URL builder, en-têtes tier, normalisation contents, cycle de vie AEAD/OAuth2, multi-instances, résilience, streaming, STT Zéro-RAM et discovery.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.66.0.2: Test auto-dégradation HTTP 400 thinking sur call(), transcribe_stt() et masquage discovery.
# 6.66.0.1: Création initiale de la suite de tests anti-régression pour gemini-vertex.

from __future__ import annotations

import asyncio
import copy
import gc
import importlib.util
import json
import os
import secrets
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
from fastapi import HTTPException

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
ROUTERS_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_crypto  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
from echo_http import FatalAPIError  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import get_engine  # noqa: E402
from engines._gemini_shared import codec as gemini_codec  # noqa: E402
from engines.engine_db import EngineDbStore, get_user_engine_db_path  # noqa: E402
from engines.gemini_vertex import ENGINE_SPEC, GeminiVertexEngine  # noqa: E402
from engines.gemini_vertex.auth import (  # noqa: E402
    KV_ACCESS_TOKEN,
    KV_LAST_REFRESH,
    KV_USER_EMAIL,
    build_vertex_headers,
    load_vertex_credentials_record,
    save_vertex_kv_runtime,
    try_refresh_vertex_401,
)
from engines.gemini_vertex.constants import (  # noqa: E402
    ENGINE_ID,
    VERTEX_SERVICE_TIER_HEADER,
    build_vertex_endpoint_url,
    build_vertex_publisher_models_url,
    get_vertex_api_host,
)
from engines.gemini_vertex.discovery import clear_discovery_cache  # noqa: E402
from engines.gemini_vertex.oauth_flow import (  # noqa: E402
    _ACTIVE_PKCE_FLOWS,
    cancel_vertex_oauth_flow,
    delete_vertex_credentials,
    save_vertex_credentials,
)

_ISOLATION_GUARD = ModuleIsolationGuard()

_TEST_CLIENT_ID = "1234567890-testapp.apps.googleusercontent.com"
_TEST_CLIENT_ID_2 = "9876543210-otherapp.apps.googleusercontent.com"
_TEST_PROJECT_ID = "my-vertex-proj-01"
_TEST_PROJECT_ID_2 = "my-vertex-proj-02"


def _fake_access_token(suffix: str = "tok-initial") -> str:
    return "".join(["ya", "29", ".", suffix])


def _fake_client_secret(suffix: str = "secret-one-0001") -> str:
    return "".join(["GOC", "SPX", "-", suffix])


def _fake_refresh_token(suffix: str = "rt-durable-0001") -> str:
    return "".join(["1//", "fake-", suffix])


def _patch_vault_key(tc: unittest.TestCase) -> None:
    patcher = mock.patch.dict(os.environ, {"ECHO_VAULT_ENCRYPTION_KEY": secrets.token_hex(32)})
    patcher.start()
    echo_crypto._SCOPED_KEY_CACHE.clear()
    tc.addCleanup(echo_crypto._SCOPED_KEY_CACHE.clear)
    tc.addCleanup(patcher.stop)


def _seed_vertex_creds(
    user_id: str,
    engine_id: str,
    users_root: str,
    *,
    client_id: str = _TEST_CLIENT_ID,
    client_secret: str | None = None,
    project_id: str = _TEST_PROJECT_ID,
    location: str = "global",
    refresh_token: str | None = None,
    user_email: str = "alice@example.com",
    enabled: bool = True,
) -> dict[str, Any]:
    creds = {
        "client_id": client_id,
        "client_secret": client_secret if client_secret is not None else _fake_client_secret(),
        "project_id": project_id,
        "location": location,
        "refresh_token": refresh_token if refresh_token is not None else _fake_refresh_token(),
        "user_email": user_email,
        "auth_mode": "vertex_oauth2",
    }
    EchoStateManager(user_id=user_id, db_root_dir=users_root).save_engine_credentials(
        engine_id, "pkce_ssh", creds, enabled=enabled
    )
    return creds


def _seed_kv_token(
    engine: GeminiVertexEngine,
    user_id: str,
    users_root: str,
    token: str,
    *,
    last_refresh: float | None = None,
) -> EngineDbStore:
    db = EngineDbStore(engine.spec, users_root=users_root)
    save_vertex_kv_runtime(
        db,
        user_id,
        access_token=token,
        last_refresh=time.time() if last_refresh is None else last_refresh,
    )
    return db


def _load_engine_auth_helpers():
    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    runtime_mod = types.ModuleType("echo_server.echo.runtime")
    runtime_mod.ensure_echo_sys_path = lambda: None
    identity_mod = types.ModuleType("echo_server.echo.identity_bridge")
    identity_mod.ensure_user_identity_db = lambda uid, *_a, **_kw: echo_db_schema.ensure_db(
        echo_paths.get_echo_identity_db_path(uid),
        echo_db_schema.DB_KIND_IDENTITY,
    )
    stubs = {
        "open_webui": owui_pkg,
        "echo_server.echo": echo_pkg,
        "echo_server.echo.runtime": runtime_mod,
        "echo_server.echo.identity_bridge": identity_mod,
    }
    spec = importlib.util.spec_from_file_location(
        "test_vertex_engine_auth_helpers",
        str(ROUTERS_DIR / "_engine_auth_helpers.py"),
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    return mod


def _make_response(status_code: int, payload: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
    req = httpx.Request("POST", "https://aiplatform.googleapis.com/v1/mock")
    return httpx.Response(status_code=status_code, json=payload, headers=headers or {}, request=req)


class _FakeStreamResponse:
    def __init__(self, status_code: int, chunks: list[bytes], err_text: str = "", headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self._chunks = chunks
        self._err_text = err_text
        self.headers = httpx.Headers(headers or {})
        self.request = httpx.Request("POST", "https://aiplatform.googleapis.com/v1/mock")

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def aread(self) -> bytes:
        return self._err_text.encode("utf-8")

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=self.request, response=httpx.Response(self.status_code, request=self.request)
            )


class _RecordingHttpClient:
    def __init__(self, post_responses: list[httpx.Response] | None = None, stream_responses: list[_FakeStreamResponse] | None = None, get_responses: list[httpx.Response] | None = None) -> None:
        self.post_responses = list(post_responses or [])
        self.stream_responses = list(stream_responses or [])
        self.get_responses = list(get_responses or [])
        self.calls: list[dict[str, Any]] = []

    async def _materialize(self, content: Any) -> bytes:
        if content is None:
            return b""
        if isinstance(content, (bytes, bytearray)):
            return bytes(content)
        chunks: list[bytes] = []
        async for part in content:
            chunks.append(part)
        return b"".join(chunks)

    def build_request(self, method: str, url: str, headers: dict[str, str] | None = None, content: Any = None, timeout: Any = None) -> dict[str, Any]:
        return {"method": method, "url": url, "headers": dict(headers or {}), "content": content, "timeout": timeout}

    async def send(self, req: dict[str, Any]) -> httpx.Response:
        raw = await self._materialize(req["content"])
        self.calls.append({"method": req["method"], "url": req["url"], "headers": req["headers"], "body_bytes": raw})
        return self.post_responses.pop(0)

    async def post(self, url: str, content: Any = None, headers: dict[str, str] | None = None, data: Any = None, timeout: Any = None) -> httpx.Response:
        raw = await self._materialize(content)
        self.calls.append({"method": "POST", "url": url, "headers": dict(headers or {}), "body_bytes": raw, "data": data})
        return self.post_responses.pop(0)

    async def get(self, url: str, headers: dict[str, str] | None = None, timeout: Any = None) -> httpx.Response:
        self.calls.append({"method": "GET", "url": url, "headers": dict(headers or {})})
        return self.get_responses.pop(0)

    def stream(self, method: str, url: str, headers: dict[str, str] | None = None, content: Any = None, timeout: Any = None) -> _FakeStreamResponse:
        body_bytes = bytes(content) if isinstance(content, (bytes, bytearray)) else b""
        self.calls.append({"method": f"STREAM_{method}", "url": url, "headers": dict(headers or {}), "body_bytes": body_bytes})
        return self.stream_responses.pop(0)


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    clear_discovery_cache()
    _ACTIVE_PKCE_FLOWS.clear()
    _ISOLATION_GUARD.restore()


class TestVertexUrlBuilders(unittest.TestCase):
    """1. Construction des URLs Vertex AI (global sans préfixe vs régions dédiées)."""

    def test_global_empty_and_uppercase_location_never_prefixes_host(self) -> None:
        for loc in ("global", "", "GLOBAL", "  Global "):
            self.assertEqual(get_vertex_api_host(loc), "aiplatform.googleapis.com")
            ep = build_vertex_endpoint_url(_TEST_PROJECT_ID, loc, "gemini-helium", "generateContent")
            self.assertEqual(
                ep,
                f"https://aiplatform.googleapis.com/v1/projects/{_TEST_PROJECT_ID}/locations/global/publishers/google/models/gemini-helium:generateContent",
            )
            self.assertNotIn("global-aiplatform.googleapis.com", ep)
            pub_url = build_vertex_publisher_models_url(loc, page_size=50, page_token="tok/1")
            self.assertEqual(
                pub_url,
                "https://aiplatform.googleapis.com/v1beta1/publishers/google/models?pageSize=50&pageToken=tok%2F1",
            )

    def test_regional_location_prefixes_host(self) -> None:
        self.assertEqual(get_vertex_api_host("europe-west4"), "europe-west4-aiplatform.googleapis.com")
        ep = build_vertex_endpoint_url(_TEST_PROJECT_ID, "europe-west4", "gemini-4-carbon", "streamGenerateContent")
        self.assertEqual(
            ep,
            f"https://europe-west4-aiplatform.googleapis.com/v1/projects/{_TEST_PROJECT_ID}/locations/europe-west4/publishers/google/models/gemini-4-carbon:streamGenerateContent",
        )
        pub_url = build_vertex_publisher_models_url("europe-west4")
        self.assertEqual(
            pub_url,
            "https://europe-west4-aiplatform.googleapis.com/v1beta1/publishers/google/models?pageSize=100",
        )


class TestVertexServiceTierAndContents(unittest.IsolatedAsyncioTestCase):
    """2 & 3. En-tête X-Vertex-AI-LLM-Shared-Request-Type, absence de serviceTier JSON, escalade AUTO et normalisation contents."""

    def setUp(self) -> None:
        _patch_vault_key(self)
        self.engine = GeminiVertexEngine()

    def test_build_vertex_headers_tier_mapping(self) -> None:
        tok = _fake_access_token("hdr")
        self.assertEqual(build_vertex_headers(tok, _TEST_PROJECT_ID, wire_tier="flex")[VERTEX_SERVICE_TIER_HEADER], "flex")
        self.assertEqual(build_vertex_headers(tok, _TEST_PROJECT_ID, wire_tier="priority")[VERTEX_SERVICE_TIER_HEADER], "priority")
        self.assertNotIn(VERTEX_SERVICE_TIER_HEADER, build_vertex_headers(tok, _TEST_PROJECT_ID, wire_tier=None))
        self.assertNotIn(VERTEX_SERVICE_TIER_HEADER, build_vertex_headers(tok, _TEST_PROJECT_ID, wire_tier=""))

    async def test_call_and_stream_headers_never_emit_service_tier_in_json_and_auto_escalates(self) -> None:
        ok_payload = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_tier", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_tier", tmp, _fake_access_token("tier-tok"))

            # FLEX / PRIORITY / STANDARD explicites
            for tier, expected_hdr in (("FLEX", "flex"), ("PRIORITY", "priority"), ("STANDARD", None)):
                client = _RecordingHttpClient(post_responses=[_make_response(200, ok_payload)])
                await self.engine.call(
                    "gemini-helium",
                    {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
                    "u_tier",
                    service_tier=tier,
                    http_client=client,
                    users_root=tmp,
                )
                req = client.calls[0]
                self.assertEqual(req["headers"].get(VERTEX_SERVICE_TIER_HEADER), expected_hdr)
                body = json.loads(req["body_bytes"].decode("utf-8"))
                self.assertNotIn("serviceTier", body)
                self.assertNotIn(b"serviceTier", req["body_bytes"])

            # Stream SSE ne contient jamais serviceTier dans le JSON
            sse_data = b'data: {"candidates":[{"content":{"parts":[{"text":"hi"}]}}]}\n\n'
            stream_client = _RecordingHttpClient(stream_responses=[_FakeStreamResponse(200, [sse_data])])
            chunks = [
                ev
                async for ev in self.engine.stream(
                    "gemini-helium",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_tier",
                    service_tier="PRIORITY",
                    http_client=stream_client,
                    users_root=tmp,
                )
            ]
            self.assertEqual(len(chunks), 1)
            sreq = stream_client.calls[0]
            self.assertEqual(sreq["headers"].get(VERTEX_SERVICE_TIER_HEADER), "priority")
            self.assertNotIn("serviceTier", json.loads(sreq["body_bytes"].decode("utf-8")))

            # Escalade 503 / 504 en mode AUTO : flex -> absent (STANDARD) -> priority
            esc_client = _RecordingHttpClient(
                post_responses=[
                    _make_response(503, {"error": {"code": 503, "message": "overloaded"}}),
                    _make_response(504, {"error": {"code": 504, "message": "timeout"}}),
                    _make_response(200, ok_payload),
                ]
            )
            with mock.patch("engines.gemini_vertex.driver.asyncio.sleep", new=mock.AsyncMock()):
                res = await self.engine.call(
                    "gemini-helium",
                    {"contents": [{"role": "user", "parts": [{"text": "esc"}]}]},
                    "u_tier",
                    service_tier="AUTO",
                    http_client=esc_client,
                    users_root=tmp,
                )
            self.assertEqual(res, ok_payload)
            seen_tiers = [c["headers"].get(VERTEX_SERVICE_TIER_HEADER) for c in esc_client.calls]
            self.assertEqual(seen_tiers, ["flex", None, "priority"])
            for c in esc_client.calls:
                self.assertNotIn("serviceTier", json.loads(c["body_bytes"].decode("utf-8")))

    def test_normalize_vertex_contents_roles_signatures_inline_data_immutable(self) -> None:
        raw = [
            {"parts": [{"text": "no role"}]},
            {"role": "", "parts": [{"text": "empty role"}]},
            {
                "role": "assistant",
                "parts": [
                    {"functionCall": {"name": "tool_a", "args": {}}, "thoughtSignature": "sig-real-1"},
                    {"inline_data": {"mime_type": "image/png", "data": "AAAA"}},
                ],
            },
            {
                "role": "assistant",
                "parts": [{"functionCall": {"name": "tool_b", "args": {}}}],
            },
        ]
        snapshot = copy.deepcopy(raw)
        norm = GeminiVertexEngine._normalize_vertex_contents(raw)
        self.assertEqual(raw, snapshot)  # entrée non mutée
        self.assertEqual(norm[0]["role"], "user")
        self.assertEqual(norm[1]["role"], "user")
        self.assertEqual(norm[2]["role"], "model")
        self.assertEqual(norm[2]["parts"][0]["thoughtSignature"], "sig-real-1")
        self.assertEqual(norm[2]["parts"][1]["inlineData"]["mimeType"], "image/png")
        self.assertEqual(norm[3]["role"], "model")
        self.assertEqual(norm[3]["parts"][0]["thoughtSignature"], "skip_thought_signature_validator")


class TestVertexAeadLifecycleAndOAuthGuard(unittest.IsolatedAsyncioTestCase):
    """4. Cycle de vie AEAD, rotation/révocation OAuth et garde start_auth_flow / handle_oauth_start."""

    def setUp(self) -> None:
        _patch_vault_key(self)
        self.engine = GeminiVertexEngine()
        _ACTIVE_PKCE_FLOWS.clear()
        self.addCleanup(_ACTIVE_PKCE_FLOWS.clear)

    async def test_progressive_save_preservation_revocation_and_secret_hygiene(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = EngineDbStore(self.engine.spec, users_root=tmp)
            uid = "u_aead"

            # Sauvegarde progressive : client_id + client_secret, puis project_id + location
            st1 = await save_vertex_credentials(
                uid, ENGINE_ID, db,
                {"client_id": _TEST_CLIENT_ID, "client_secret": _fake_client_secret("s1-aaaa")},
                users_root=tmp,
            )
            self.assertFalse(st1["oauth_connected"])
            self.assertTrue(st1["fields"]["client_id"]["configured"])
            self.assertFalse(st1["fields"]["project_id"]["configured"])

            st2 = await save_vertex_credentials(
                uid, ENGINE_ID, db,
                {"project_id": _TEST_PROJECT_ID, "location": "europe-west4"},
                users_root=tmp,
            )
            self.assertFalse(st2["oauth_connected"])
            self.assertEqual(st2["project_id"], _TEST_PROJECT_ID)
            self.assertEqual(st2["user_tier"], "europe-west4")

            # Injection d'un jeton OAuth complet + token runtime en engine_kv
            _seed_vertex_creds(
                uid, ENGINE_ID, tmp,
                client_secret=_fake_client_secret("s1-aaaa"),
                location="europe-west4",
                refresh_token=_fake_refresh_token("rt-keep"),
                user_email="bob@example.com",
            )
            save_vertex_kv_runtime(db, uid, access_token=_fake_access_token("kv-1"), user_email="bob@example.com")

            # Vérification hygiène stricte : pas de refresh_token dans engine_kv, pas d'access_token dans AEAD
            self.assertIsNone(db.get_kv(uid, "refresh_token"))
            aead_now, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertNotIn("access_token", aead_now)
            self.assertNotIn(KV_ACCESS_TOKEN, aead_now)

            # Changement de project_id / location conserve refresh_token + user_email + access_token
            await save_vertex_credentials(uid, ENGINE_ID, db, {"project_id": _TEST_PROJECT_ID_2}, users_root=tmp)
            await save_vertex_credentials(uid, ENGINE_ID, db, {"location": "global"}, users_root=tmp)
            aead_after_proj, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertEqual(aead_after_proj.get("refresh_token"), _fake_refresh_token("rt-keep"))
            self.assertEqual(aead_after_proj.get("user_email"), "bob@example.com")
            self.assertEqual(db.get_kv(uid, KV_ACCESS_TOKEN), _fake_access_token("kv-1"))

            # Suppression ciblée location conserve OAuth
            await delete_vertex_credentials(uid, ENGINE_ID, db, field_key="location", users_root=tmp)
            aead_after_del_loc, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertEqual(aead_after_del_loc.get("refresh_token"), _fake_refresh_token("rt-keep"))
            self.assertEqual(db.get_kv(uid, KV_ACCESS_TOKEN), _fake_access_token("kv-1"))

            # Changement de client_id révoque refresh_token, user_email et oauth_access_token
            await save_vertex_credentials(uid, ENGINE_ID, db, {"client_id": _TEST_CLIENT_ID_2}, users_root=tmp)
            aead_after_cid, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertNotIn("refresh_token", aead_after_cid)
            self.assertNotIn("user_email", aead_after_cid)
            self.assertIsNone(db.get_kv(uid, KV_ACCESS_TOKEN))

            # Re-seed et test changement client_secret -> révocation
            _seed_vertex_creds(
                uid, ENGINE_ID, tmp, client_id=_TEST_CLIENT_ID_2, client_secret=_fake_client_secret("s1-aaaa"),
                refresh_token=_fake_refresh_token("rt-2"), user_email="bob@example.com",
            )
            save_vertex_kv_runtime(db, uid, access_token=_fake_access_token("kv-2"), user_email="bob@example.com")
            await save_vertex_credentials(uid, ENGINE_ID, db, {"client_secret": _fake_client_secret("s2-bbbb")}, users_root=tmp)
            aead_after_csec, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertNotIn("refresh_token", aead_after_csec)
            self.assertIsNone(db.get_kv(uid, KV_ACCESS_TOKEN))

            # Re-seed et test suppression ciblée client_secret -> révocation
            _seed_vertex_creds(
                uid, ENGINE_ID, tmp, client_id=_TEST_CLIENT_ID_2, client_secret=_fake_client_secret("s2-bbbb"),
                refresh_token=_fake_refresh_token("rt-3"), user_email="bob@example.com",
            )
            save_vertex_kv_runtime(db, uid, access_token=_fake_access_token("kv-3"), user_email="bob@example.com")
            await delete_vertex_credentials(uid, ENGINE_ID, db, field_key="client_secret", users_root=tmp)
            aead_after_del_csec, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertNotIn("refresh_token", aead_after_del_csec)
            self.assertIsNone(db.get_kv(uid, KV_ACCESS_TOKEN))

            # Re-seed et déconnexion (field_key=None) -> révoque OAuth mais conserve les 4 champs config
            _seed_vertex_creds(
                uid, ENGINE_ID, tmp, client_id=_TEST_CLIENT_ID_2, client_secret=_fake_client_secret("s2-bbbb"),
                project_id=_TEST_PROJECT_ID_2, location="us-central1",
                refresh_token=_fake_refresh_token("rt-4"), user_email="bob@example.com",
            )
            save_vertex_kv_runtime(db, uid, access_token=_fake_access_token("kv-4"), user_email="bob@example.com")
            await delete_vertex_credentials(uid, ENGINE_ID, db, field_key=None, users_root=tmp)
            aead_after_disc, _ = load_vertex_credentials_record(uid, ENGINE_ID, users_root=tmp)
            self.assertNotIn("refresh_token", aead_after_disc)
            self.assertNotIn("user_email", aead_after_disc)
            for k in ("client_id", "client_secret", "project_id", "location"):
                self.assertTrue(bool(aead_after_disc.get(k)), f"{k} doit être conservé après déconnexion")
            self.assertIsNone(db.get_kv(uid, KV_ACCESS_TOKEN))
            self.assertIsNone(db.get_kv(uid, KV_USER_EMAIL))
            self.assertIsNone(db.get_kv(uid, KV_LAST_REFRESH))

    async def test_start_auth_flow_missing_fields_raises_value_error_and_http_400(self) -> None:
        helpers = _load_engine_auth_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            db = EngineDbStore(self.engine.spec, users_root=tmp)
            # Aucun champ renseigné -> ValueError
            with self.assertRaises(ValueError):
                await self.engine.start_auth_flow("u_guard", users_root=tmp)

            # Seulement client_id + client_secret (project_id manquant) -> ValueError
            await save_vertex_credentials(
                "u_guard", ENGINE_ID, db,
                {"client_id": _TEST_CLIENT_ID, "client_secret": _fake_client_secret("g-1111")},
                users_root=tmp,
            )
            with self.assertRaises(ValueError):
                await self.engine.start_auth_flow("u_guard", users_root=tmp)

            # handle_oauth_start mappe ValueError en HTTPException(status_code=400)
            with self.assertRaises(HTTPException) as ctx:
                await helpers.handle_oauth_start(
                    ENGINE_ID, None, "u_guard", tmp, "fr",
                )
            self.assertEqual(ctx.exception.status_code, 400)


class TestVertexMultiInstancesAndForcedMode(unittest.IsolatedAsyncioTestCase):
    """5. Isolation multi-instances (gemini-vertex vs gemini-vertex-2) et mode forced (_admin)."""

    def setUp(self) -> None:
        _patch_vault_key(self)
        _ACTIVE_PKCE_FLOWS.clear()
        self.addCleanup(_ACTIVE_PKCE_FLOWS.clear)

    async def test_pkce_flows_isolated_by_uid_and_instance_id(self) -> None:
        eng1 = get_engine("gemini-vertex")
        eng2 = get_engine("gemini-vertex-2")
        self.assertIsNot(eng1, eng2)

        uid = "u_pkce_iso"
        started_1 = asyncio.Event()
        started_2 = asyncio.Event()

        async def _waiter(ev: asyncio.Event) -> None:
            ev.set()
            await asyncio.sleep(10)

        t1 = asyncio.create_task(_waiter(started_1))
        t2 = asyncio.create_task(_waiter(started_2))
        await asyncio.gather(started_1.wait(), started_2.wait())

        _ACTIVE_PKCE_FLOWS[(uid, "gemini-vertex")] = {
            "engine_id": "gemini-vertex", "active": True, "task": t1, "ssh_server": None,
            "started_at": time.time(), "ttl_sec": 300,
        }
        _ACTIVE_PKCE_FLOWS[(uid, "gemini-vertex-2")] = {
            "engine_id": "gemini-vertex-2", "active": True, "task": t2, "ssh_server": None,
            "started_at": time.time(), "ttl_sec": 300,
        }

        with tempfile.TemporaryDirectory() as tmp:
            s1 = eng1.get_auth_status(uid, users_root=tmp)
            s2 = eng2.get_auth_status(uid, users_root=tmp)
            self.assertEqual(s1["pkce_flow"]["engine_id"], "gemini-vertex")
            self.assertEqual(s2["pkce_flow"]["engine_id"], "gemini-vertex-2")
            self.assertTrue(s1["pkce_flow"]["active"])
            self.assertTrue(s2["pkce_flow"]["active"])

            await cancel_vertex_oauth_flow(uid, "gemini-vertex")
            self.assertFalse(_ACTIVE_PKCE_FLOWS[(uid, "gemini-vertex")]["active"])
            self.assertTrue(_ACTIVE_PKCE_FLOWS[(uid, "gemini-vertex-2")]["active"])
            self.assertFalse(t2.done())

            await cancel_vertex_oauth_flow(uid, "gemini-vertex-2")
            self.assertFalse(_ACTIVE_PKCE_FLOWS[(uid, "gemini-vertex-2")]["active"])

    async def test_dbs_and_aead_isolated_plus_forced_admin_double_ledger(self) -> None:
        eng2 = get_engine("gemini-vertex-2")
        with tempfile.TemporaryDirectory() as user_tmp, tempfile.TemporaryDirectory() as admin_tmp:
            p1 = get_user_engine_db_path("u_iso", "gemini-vertex", users_root=user_tmp)
            p2 = get_user_engine_db_path("u_iso", "gemini-vertex-2", users_root=user_tmp)
            self.assertTrue(p1.endswith("engine-gemini-vertex.db"))
            self.assertTrue(p2.endswith("engine-gemini-vertex-2.db"))
            self.assertNotEqual(p1, p2)

            _seed_vertex_creds("u_iso", "gemini-vertex", user_tmp, project_id=_TEST_PROJECT_ID)
            _seed_vertex_creds("u_iso", "gemini-vertex-2", user_tmp, project_id=_TEST_PROJECT_ID_2)
            c1, _ = load_vertex_credentials_record("u_iso", "gemini-vertex", users_root=user_tmp)
            c2, _ = load_vertex_credentials_record("u_iso", "gemini-vertex-2", users_root=user_tmp)
            self.assertEqual(c1["project_id"], _TEST_PROJECT_ID)
            self.assertEqual(c2["project_id"], _TEST_PROJECT_ID_2)

            # Mode forced : lit creds _admin dans admin_tmp et double-écrit usage_ledger
            _seed_vertex_creds("_admin", "gemini-vertex-2", admin_tmp, project_id="admin-forced-proj")
            _seed_kv_token(eng2, "_admin", admin_tmp, _fake_access_token("admin-tok"))
            ok_payload = {
                "candidates": [{"content": {"parts": [{"text": "forced ok"}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30},
            }
            client = _RecordingHttpClient(post_responses=[_make_response(200, ok_payload)])
            res = await eng2.call(
                "gemini-helium",
                {"contents": [{"role": "user", "parts": [{"text": "hello"}]}]},
                "u_end_user",
                http_client=client,
                users_root=user_tmp,
                cred_user_id="_admin",
                cred_users_root=admin_tmp,
            )
            self.assertEqual(res, ok_payload)
            self.assertEqual(client.calls[0]["headers"]["x-goog-user-project"], "admin-forced-proj")
            self.assertEqual(client.calls[0]["headers"]["Authorization"], f"Bearer {_fake_access_token('admin-tok')}")

            user_summary = EngineDbStore(eng2.spec, users_root=user_tmp).get_usage_summary("u_end_user")
            admin_summary = EngineDbStore(eng2.spec, users_root=admin_tmp).get_usage_summary("_admin")
            self.assertEqual(user_summary["gemini-helium"]["input_tokens"], 120)
            self.assertEqual(user_summary["gemini-helium"]["output_tokens"], 30)
            self.assertEqual(admin_summary["gemini-helium"]["input_tokens"], 120)
            self.assertEqual(admin_summary["gemini-helium"]["output_tokens"], 30)


class TestVertexResilienceStreamSttAndDiscovery(unittest.IsolatedAsyncioTestCase):
    """6. Refresh 401 hors slot, HTTP 400 immédiat, stream SSE, STT Zéro-RAM et fallback discovery."""

    def setUp(self) -> None:
        _patch_vault_key(self)
        self.engine = GeminiVertexEngine()
        clear_discovery_cache()
        self.addCleanup(clear_discovery_cache)

    async def test_401_refreshes_outside_slot_and_retries_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_401", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_401", tmp, _fake_access_token("stale"))
            ok_payload = {"candidates": [{"content": {"parts": [{"text": "after-refresh"}]}}]}
            client = _RecordingHttpClient(
                post_responses=[
                    _make_response(401, {"error": {"code": 401, "message": "expired"}}),
                    _make_response(200, ok_payload),
                ]
            )
            slot_depth = 0
            depth_during_refresh: list[int] = []
            orig_slot = self.engine.scheduler.slot

            class _TrackedSlot:
                def __init__(self, cm):
                    self._cm = cm

                async def __aenter__(self):
                    nonlocal slot_depth
                    res = await self._cm.__aenter__()
                    slot_depth += 1
                    return res

                async def __aexit__(self, *args):
                    nonlocal slot_depth
                    slot_depth -= 1
                    return await self._cm.__aexit__(*args)

            async def _fake_refresh(*args, **kwargs):
                depth_during_refresh.append(slot_depth)
                return _fake_access_token("refreshed")

            with (
                mock.patch.object(self.engine.scheduler, "slot", side_effect=lambda *a, **kw: _TrackedSlot(orig_slot(*a, **kw))),
                mock.patch("engines.gemini_vertex.driver.try_refresh_vertex_401", side_effect=_fake_refresh) as ref_mock,
            ):
                res = await self.engine.call(
                    "gemini-helium",
                    {"contents": [{"role": "user", "parts": [{"text": "q"}]}]},
                    "u_401",
                    http_client=client,
                    users_root=tmp,
                )
            self.assertEqual(res, ok_payload)
            self.assertEqual(len(client.calls), 2)
            self.assertEqual(depth_during_refresh, [0])  # hors slot scheduler
            ref_mock.assert_awaited_once()
            self.assertEqual(client.calls[0]["headers"]["Authorization"], f"Bearer {_fake_access_token('stale')}")
            self.assertEqual(client.calls[1]["headers"]["Authorization"], f"Bearer {_fake_access_token('refreshed')}")

            # Vérifie que try_refresh_vertex_401 lui-même appelle l'endpoint token et met à jour engine_kv
            db = EngineDbStore(self.engine.spec, users_root=tmp)
            tok_client = _RecordingHttpClient(post_responses=[_make_response(200, {"access_token": _fake_access_token("direct-ref")})])
            new_tok = await try_refresh_vertex_401(
                "u_401", ENGINE_ID, db, users_root=tmp, failed_token=_fake_access_token("stale"), client=tok_client,
            )
            self.assertEqual(new_tok, _fake_access_token("direct-ref"))
            self.assertEqual(db.get_kv("u_401", KV_ACCESS_TOKEN), _fake_access_token("direct-ref"))

    async def test_400_raises_fatal_immediately_single_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_400", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_400", tmp, _fake_access_token("ok-400"))
            client = _RecordingHttpClient(
                post_responses=[_make_response(400, {"error": {"code": 400, "message": "bad request"}})]
            )
            with self.assertRaises(FatalAPIError):
                await self.engine.call(
                    "gemini-helium",
                    {"contents": [{"role": "user", "parts": [{"text": "bad"}]}]},
                    "u_400",
                    http_client=client,
                    users_root=tmp,
                )
            self.assertEqual(len(client.calls), 1)

    async def test_stream_sse_emits_chunks_and_records_usage_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_sse", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_sse", tmp, _fake_access_token("sse-tok"))
            chunks_raw = [
                b'data: {"candidates":[{"content":{"parts":[{"text":"Bon"}]}}]}\n\n',
                b'data: {"candidates":[{"content":{"parts":[{"text":"jour"}]}}],"usageMetadata":{"promptTokenCount":40,"candidatesTokenCount":10}}\n\n',
            ]
            client = _RecordingHttpClient(stream_responses=[_FakeStreamResponse(200, chunks_raw)])
            events = [
                ev
                async for ev in self.engine.stream(
                    "gemini-helium",
                    {"contents": [{"role": "user", "parts": [{"text": "salut"}]}]},
                    "u_sse",
                    http_client=client,
                    users_root=tmp,
                )
            ]
            self.assertEqual(len(events), 2)
            text = "".join(ev["candidates"][0]["content"]["parts"][0]["text"] for ev in events)
            self.assertEqual(text, "Bonjour")
            summary = EngineDbStore(self.engine.spec, users_root=tmp).get_usage_summary("u_sse")
            self.assertEqual(summary["gemini-helium"]["input_tokens"], 40)
            self.assertEqual(summary["gemini-helium"]["output_tokens"], 10)

    async def test_transcribe_stt_zero_ram_returns_text_and_releases_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_stt", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_stt", tmp, _fake_access_token("stt-tok"))
            audio_data = b"RIFF\x00\x00\x00\x00WAVEfmt "
            before_keys = set(gemini_codec._MEM_STREAM_BUFFERS.keys())
            captured_markers: list[str] = []
            orig_register = gemini_codec.register_memory_stream

            def _spy_register(raw: bytes) -> str:
                m = orig_register(raw)
                captured_markers.append(m)
                return m

            client = _RecordingHttpClient(
                post_responses=[
                    _make_response(200, {
                        "candidates": [{"content": {"parts": [{"text": "thought", "thought": True}, {"text": "Hello STT"}]}}],
                    })
                ]
            )
            with (
                mock.patch("engines.gemini_vertex.driver.register_memory_stream", side_effect=_spy_register),
                mock.patch("engines.gemini_vertex.driver._get_global_client", new=mock.AsyncMock(return_value=client)),
            ):
                transcript = await self.engine.transcribe_stt(
                    audio_data, "audio/wav", "Transcris", "u_stt", users_root=tmp,
                )
            self.assertEqual(transcript, "Hello STT")
            self.assertEqual(len(captured_markers), 1)
            self.assertEqual(set(gemini_codec._MEM_STREAM_BUFFERS.keys()), before_keys)
            # Le flux Zéro-RAM a bien sérialisé l'audio en base64 dans le corps envoyé
            self.assertIn(b"UklGR", client.calls[0]["body_bytes"])

    async def test_discover_models_falls_back_gracefully_on_403_and_404(self) -> None:
        expected_static = sorted(mid for mid, ms in ENGINE_SPEC.models.items() if not ms.is_template)
        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_disc", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_disc", tmp, _fake_access_token("disc-tok"))
            for code in (403, 404):
                clear_discovery_cache()
                fake_client = _RecordingHttpClient(get_responses=[_make_response(code, {"error": {"code": code}})])
                with mock.patch("engines.gemini_vertex.discovery._get_global_client", new=mock.AsyncMock(return_value=fake_client)):
                    models = await self.engine.discover_models("u_disc", users_root=tmp)
                ids = sorted(m["id"] for m in models)
                self.assertEqual(ids, expected_static)
                for m in models:
                    self.assertFalse(m.get("is_template", False))

    async def test_http_400_thinking_auto_degrades_call_stt_and_hides_discovery(self) -> None:
        from engines._gemini_shared import load_gemini_model_thinking_supported

        err_400 = _make_response(400, {
            "error": {"code": 400, "message": "Thinking level is not supported for this model.", "status": "INVALID_ARGUMENT"},
        })
        ok_1 = _make_response(200, {"candidates": [{"content": {"parts": [{"text": "vertex-ok-1"}]}}]})
        ok_2 = _make_response(200, {"candidates": [{"content": {"parts": [{"text": "vertex-ok-2"}]}}]})
        ok_stt = _make_response(200, {"candidates": [{"content": {"parts": [{"text": "vertex-stt-ok"}]}}]})

        with tempfile.TemporaryDirectory() as tmp:
            _seed_vertex_creds("u_vdeg", ENGINE_ID, tmp)
            _seed_kv_token(self.engine, "u_vdeg", tmp, _fake_access_token("vdeg-tok"))
            client = _RecordingHttpClient(post_responses=[err_400, ok_1, ok_2, err_400, ok_stt])
            with mock.patch("engines.gemini_vertex.driver._get_global_client", new=mock.AsyncMock(return_value=client)):
                r1 = await self.engine.call(
                    "gemini-transcribe-1",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_vdeg", requested_thinking="low", users_root=tmp,
                )
                self.assertEqual(r1["candidates"][0]["content"]["parts"][0]["text"], "vertex-ok-1")
                self.assertIn("thinkingConfig", json.loads(client.calls[0]["body_bytes"].decode("utf-8"))["generationConfig"])
                self.assertNotIn("thinkingConfig", json.loads(client.calls[1]["body_bytes"].decode("utf-8"))["generationConfig"])
                db = EngineDbStore(self.engine.spec, users_root=tmp)
                self.assertIs(load_gemini_model_thinking_supported(db, "u_vdeg", "gemini-transcribe-1"), False)

                # 2e appel : 0 retry, thinkingConfig absent dès le 1er envoi
                r2 = await self.engine.call(
                    "gemini-transcribe-1",
                    {"contents": [{"role": "user", "parts": [{"text": "hi again"}]}]},
                    "u_vdeg", requested_thinking="low", users_root=tmp,
                )
                self.assertEqual(r2["candidates"][0]["content"]["parts"][0]["text"], "vertex-ok-2")
                self.assertEqual(len(client.calls), 3)
                self.assertNotIn("thinkingConfig", json.loads(client.calls[2]["body_bytes"].decode("utf-8"))["generationConfig"])

                # transcribe_stt() sur modèle neuf auto-dégrade aussi et persiste False
                txt = await self.engine.transcribe_stt(
                    b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav", "Transcris", "u_vdeg",
                    target_model="gemini-transcribe-2", users_root=tmp,
                )
                self.assertEqual(txt, "vertex-stt-ok")
                self.assertEqual(len(client.calls), 5)
                self.assertIn("thinkingConfig", json.loads(client.calls[3]["body_bytes"].decode("utf-8"))["generationConfig"])
                self.assertNotIn("thinkingConfig", json.loads(client.calls[4]["body_bytes"].decode("utf-8"))["generationConfig"])
                self.assertIs(load_gemini_model_thinking_supported(db, "u_vdeg", "gemini-transcribe-2"), False)

            probed = [{"id": "gemini-transcribe-1", "label": "Transcribe", "roles": frozenset({"chat", "stt"})}]
            with mock.patch("engines.gemini_vertex.discovery.probe_vertex_publisher_models", new=mock.AsyncMock(return_value=(True, 200, probed))):
                models = await self.engine.discover_models("u_vdeg", users_root=tmp)
            by_id = {m["id"]: m for m in models}
            self.assertIsNone(by_id["gemini-transcribe-1"]["thinking"])

    async def test_refresh_locks_released_by_gc(self) -> None:
        from engines.gemini_vertex.auth import _REFRESH_LOCKS, _get_refresh_lock

        loop = asyncio.get_running_loop()
        key = ("u_gc_lock", ENGINE_ID)
        lock = _get_refresh_lock("u_gc_lock", ENGINE_ID)
        self.assertIs(_get_refresh_lock("u_gc_lock", ENGINE_ID), lock)
        loop_locks = _REFRESH_LOCKS[loop]
        self.assertIn(key, loop_locks)

        del lock
        gc.collect()
        self.assertNotIn(key, loop_locks)

    def test_discovery_cache_ttl_purge_and_max_entries_eviction(self) -> None:
        from engines.gemini_vertex import discovery as v_disc

        now = 1000.0
        v_disc.clear_discovery_cache()
        self.addCleanup(v_disc.clear_discovery_cache)
        with mock.patch.object(v_disc, "_DISCOVERY_CACHE_MAX_ENTRIES", 3):
            with v_disc._DISCOVERY_LOCK:
                v_disc._DISCOVERY_CACHE[("u_exp", ENGINE_ID, "p", "global")] = (
                    (now - 20.0) - v_disc._DISCOVERY_CACHE_TTL_SEC - 1.0, [{"id": "old-exp"}],
                )
                v_disc._store_discovery_cache(("u1", ENGINE_ID, "p", "global"), now - 20.0, [{"id": "m1"}])
                self.assertNotIn(("u_exp", ENGINE_ID, "p", "global"), v_disc._DISCOVERY_CACHE)
                v_disc._store_discovery_cache(("u2", ENGINE_ID, "p", "global"), now - 10.0, [{"id": "m2"}])
                v_disc._store_discovery_cache(("u3", ENGINE_ID, "p", "global"), now - 5.0, [{"id": "m3"}])
                v_disc._store_discovery_cache(("u4", ENGINE_ID, "p", "global"), now, [{"id": "m4"}])
                self.assertEqual(len(v_disc._DISCOVERY_CACHE), 3)
                self.assertNotIn(("u1", ENGINE_ID, "p", "global"), v_disc._DISCOVERY_CACHE)
                self.assertIn(("u2", ENGINE_ID, "p", "global"), v_disc._DISCOVERY_CACHE)
                self.assertIn(("u3", ENGINE_ID, "p", "global"), v_disc._DISCOVERY_CACHE)
                self.assertIn(("u4", ENGINE_ID, "p", "global"), v_disc._DISCOVERY_CACHE)
                # Mise à jour d'une clé existante sans éviction d'une autre clé fraîche
                v_disc._store_discovery_cache(("u2", ENGINE_ID, "p", "global"), now + 1.0, [{"id": "m2-new"}])
                self.assertEqual(len(v_disc._DISCOVERY_CACHE), 3)
                self.assertEqual(v_disc._DISCOVERY_CACHE[("u2", ENGINE_ID, "p", "global")][1], [{"id": "m2-new"}])


if __name__ == "__main__":
    unittest.main()
