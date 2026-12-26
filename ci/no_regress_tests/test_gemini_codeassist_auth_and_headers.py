# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration : rafraîchissement OAuth2 Code Assist et arrêt 401/403."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from contextlib import redirect_stdout
import io
from unittest import mock
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = ROOT / "14-owui-libs"
PIPES_DIR = ROOT / "10-owui-pipes"
for _p in (str(LIBS_DIR), str(PIPES_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_gemini_client  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
from engines import get_engine_spec  # noqa: E402
import engines.engine_db as engine_db  # noqa: E402
from engines.gemini_codeassist import auth as ca_auth  # noqa: E402
from engines.gemini_codeassist import quota as ca_quota  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: Any = None,
        text: str = "",
        chunks: Optional[list[bytes]] = None,
        url: str = "https://example.invalid/v1internal",
    ) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._json_data = json_data
        self.text = text
        self._chunks = chunks or []
        self._url = url

    def json(self) -> Any:
        return self._json_data

    async def aread(self) -> bytes:
        return self.text.encode("utf-8")

    async def aiter_lines(self) -> AsyncIterator[str]:
        for ch in self._chunks:
            for line in ch.decode("utf-8").splitlines():
                yield line

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        for ch in self._chunks:
            yield ch

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("POST", self._url)
            resp = httpx.Response(self.status_code, text=self.text, request=req)
            raise httpx.HTTPStatusError(
                f"Client error '{self.status_code}' for url '{self._url}'",
                request=req,
                response=resp,
            )


class _FakeStreamCtx:
    def __init__(self, resp: _FakeResponse) -> None:
        self._resp = resp

    async def __aenter__(self) -> _FakeResponse:
        return self._resp

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _sse_bytes(events: list[dict[str, Any]]) -> list[bytes]:
    return [f"data: {json.dumps(ev)}\n\n".encode("utf-8") for ev in events]


class TestCodeAssistOAuthRefresh(unittest.IsolatedAsyncioTestCase):
    """Vérifie le refresh OAuth2 sous verrou, la reprise 401 et l'arrêt cascade 401/403."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root_dir = Path(self._tmp.name)
        self.users_root = str(self.root_dir / "users")
        self.data_dir = str(self.root_dir / "data")
        os.makedirs(self.users_root, exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)

        self._patches = [
            patch.dict(os.environ, {
                "DATA_DIR": self.data_dir,
                "ECHO_USERS_ROOT": self.users_root,
                "ECHO_VAULT_ENCRYPTION_KEY": "0123456789abcdef" * 4,
            }),
        ]
        for mod_name in ("echo_constants", "echo_paths", "echo_terminals", "echo_state_manager", "engines.engine_db"):
            mod = __import__(mod_name, fromlist=["ECHO_USERS_ROOT"])
            if hasattr(mod, "ECHO_USERS_ROOT"):
                self._patches.append(patch.object(mod, "ECHO_USERS_ROOT", self.users_root))
        for p in self._patches:
            p.start()

        import engines
        import engines.engine_db as edb
        engines._ENGINE_INSTANCES.clear()
        engines._ADMIN_CFG_CACHE.clear()
        edb._VERIFIED_ENGINE_DBS.clear()

        from engines.engine_db import EngineDbStore
        from engines.gemini_codeassist.constants import ENGINE_SPEC
        self.db = EngineDbStore(ENGINE_SPEC, users_root=self.users_root)

    def tearDown(self) -> None:
        import engines
        import engines.engine_db as edb
        engines._ENGINE_INSTANCES.clear()
        engines._ADMIN_CFG_CACHE.clear()
        edb._VERIFIED_ENGINE_DBS.clear()
        for p in reversed(self._patches):
            p.stop()
        gc.collect()
        self._tmp.cleanup()

    def _init_user_session(self, user_id: str, chat_id: str) -> None:
        from echo_terminals import ensure_echo_session_environment
        ensure_echo_session_environment(user_id, chat_id)

    async def test_ensure_access_token_refreshes_expired_kv_token(self) -> None:
        from engines.gemini_codeassist.auth import ensure_access_token, load_oauth_credentials, save_oauth_tokens
        from engines.gemini_codeassist.constants import GOOGLE_OAUTH_TOKEN_LIFETIME, GOOGLE_OAUTH_TOKEN_URL

        uid = "u_exp"
        save_oauth_tokens(
            self.db, uid, "stale-tok", refresh_token="rt-exp",
            last_refresh=time.time() - GOOGLE_OAUTH_TOKEN_LIFETIME - 60.0,
        )
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=_FakeResponse(200, {"access_token": "fresh-tok"}, url=GOOGLE_OAUTH_TOKEN_URL))

        tok = await ensure_access_token(self.db, uid, provider={"token": "stale-tok", "refresh_token": "rt-exp"}, client=fake_client)
        self.assertEqual(tok, "fresh-tok")
        self.assertEqual(fake_client.post.await_count, 1)
        self.assertEqual(fake_client.post.call_args.args[0], GOOGLE_OAUTH_TOKEN_URL)
        self.assertEqual(load_oauth_credentials(self.db, uid)["token"], "fresh-tok")

    async def test_ensure_access_token_keeps_fresh_kv_token(self) -> None:
        from engines.gemini_codeassist.auth import ensure_access_token, save_oauth_tokens

        uid = "u_fresh"
        save_oauth_tokens(self.db, uid, "fresh-kv", refresh_token="rt-fresh", last_refresh=time.time() - 10.0)
        fake_client = MagicMock()
        fake_client.post = AsyncMock()

        tok = await ensure_access_token(self.db, uid, provider={"token": "fresh-kv", "refresh_token": "rt-fresh"}, client=fake_client)
        self.assertEqual(tok, "fresh-kv")
        self.assertEqual(fake_client.post.await_count, 0)

    async def test_ensure_access_token_direct_override_without_refresh(self) -> None:
        from engines.gemini_codeassist.auth import ensure_access_token

        fake_client = MagicMock()
        fake_client.post = AsyncMock()

        tok = await ensure_access_token(self.db, "u_direct", provider={"token": "abc"}, client=fake_client)
        self.assertEqual(tok, "abc")
        self.assertEqual(fake_client.post.await_count, 0)

    async def test_concurrent_refresh_deduplicated_by_lock(self) -> None:
        from engines.gemini_codeassist.auth import refresh_oauth_token_if_needed, save_oauth_tokens
        from engines.gemini_codeassist.constants import GOOGLE_OAUTH_TOKEN_URL

        uid = "u_lock"
        save_oauth_tokens(self.db, uid, "old-tok", refresh_token="rt-lock", last_refresh=0.0)
        post_calls = 0

        async def _fake_post(url: str, **kwargs: Any) -> _FakeResponse:
            nonlocal post_calls
            post_calls += 1
            await asyncio.sleep(0.05)
            return _FakeResponse(200, {"access_token": "new-shared-tok"}, url=url)

        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=_fake_post)

        t1, t2 = await asyncio.gather(
            refresh_oauth_token_if_needed(self.db, uid, "rt-lock", failed_token="old-tok", client=fake_client),
            refresh_oauth_token_if_needed(self.db, uid, "rt-lock", failed_token="old-tok", client=fake_client),
        )
        self.assertEqual(t1, "new-shared-tok")
        self.assertEqual(t2, "new-shared-tok")
        self.assertEqual(post_calls, 1)
        self.assertEqual(fake_client.post.call_args.args[0], GOOGLE_OAUTH_TOKEN_URL)

    async def test_driver_call_retries_once_on_401(self) -> None:
        from engines.gemini_codeassist.auth import save_oauth_tokens
        from engines.gemini_codeassist.constants import GOOGLE_OAUTH_TOKEN_URL
        from engines.gemini_codeassist.driver import GeminiCodeAssistEngine

        uid = "u_call_401"
        save_oauth_tokens(self.db, uid, "old-tok", refresh_token="rt-call", last_refresh=time.time())
        engine = GeminiCodeAssistEngine()
        provider = {"token": "old-tok", "refresh_token": "rt-call", "last_refresh": time.time(), "project_id": "proj-1"}

        refresh_calls = 0
        gen_calls = 0

        async def _fake_post(url: str, **kwargs: Any) -> _FakeResponse:
            nonlocal refresh_calls, gen_calls
            if url == GOOGLE_OAUTH_TOKEN_URL:
                refresh_calls += 1
                return _FakeResponse(200, {"access_token": "new-tok"}, url=url)
            gen_calls += 1
            if gen_calls == 1:
                return _FakeResponse(401, text="Unauthorized", url=url)
            return _FakeResponse(
                200,
                {"response": {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}},
                url=url,
            )

        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=_fake_post)

        data = await engine.call(
            "gemini-4-carbon-high",
            {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
            uid,
            providers=[provider],
            http_client=fake_client,
            users_root=self.users_root,
        )
        self.assertEqual(data["candidates"][0]["content"]["parts"][0]["text"], "ok")
        self.assertEqual(refresh_calls, 1)
        self.assertEqual(gen_calls, 2)
        self.assertIsNone(self.db.get_kv(uid, "endpoint_lock:0"))
        self.assertEqual(provider["token"], "old-tok")

    async def test_driver_stream_retries_once_on_401_pre_commit(self) -> None:
        from engines.gemini_codeassist.auth import save_oauth_tokens
        from engines.gemini_codeassist.constants import GOOGLE_OAUTH_TOKEN_URL
        from engines.gemini_codeassist.driver import GeminiCodeAssistEngine

        uid = "u_stream_401"
        save_oauth_tokens(self.db, uid, "old-tok", refresh_token="rt-stream", last_refresh=time.time())
        engine = GeminiCodeAssistEngine()
        provider = {"token": "old-tok", "refresh_token": "rt-stream", "last_refresh": time.time(), "project_id": "proj-1"}

        refresh_calls = 0
        stream_calls = 0
        retry_hits = 0

        async def _fake_post(url: str, **kwargs: Any) -> _FakeResponse:
            nonlocal refresh_calls
            self.assertEqual(url, GOOGLE_OAUTH_TOKEN_URL)
            refresh_calls += 1
            return _FakeResponse(200, {"access_token": "new-stream-tok"}, url=url)

        def _fake_stream(method: str, url: str, **kwargs: Any) -> _FakeStreamCtx:
            nonlocal stream_calls
            stream_calls += 1
            if stream_calls == 1:
                return _FakeStreamCtx(_FakeResponse(401, text="Unauthorized", url=url))
            ev = _sse_bytes([{"response": {"candidates": [{"content": {"parts": [{"text": "hello"}]}}]}}])
            return _FakeStreamCtx(_FakeResponse(200, chunks=ev, url=url))

        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=_fake_post)
        fake_client.stream = MagicMock(side_effect=_fake_stream)

        def _on_retry() -> None:
            nonlocal retry_hits
            retry_hits += 1

        events = [
            ev async for ev in engine.stream(
                "gemini-4-carbon-high",
                {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                uid,
                providers=[provider],
                is_committed=lambda: False,
                on_retry=_on_retry,
                http_client=fake_client,
                users_root=self.users_root,
            )
        ]
        self.assertEqual(events[0]["candidates"][0]["content"]["parts"][0]["text"], "hello")
        self.assertEqual(refresh_calls, 1)
        self.assertEqual(stream_calls, 2)
        self.assertEqual(retry_hits, 1)
        self.assertIsNone(self.db.get_kv(uid, "endpoint_lock:0"))

    async def test_driver_stream_aborts_on_persistent_401(self) -> None:
        from engines.gemini_codeassist.auth import save_oauth_tokens
        from engines.gemini_codeassist.constants import GOOGLE_OAUTH_TOKEN_URL
        from engines.gemini_codeassist.driver import GeminiCodeAssistEngine

        uid = "u_stream_401_persist"
        save_oauth_tokens(self.db, uid, "old-tok", refresh_token="rt-persist", last_refresh=time.time())
        engine = GeminiCodeAssistEngine()
        provider = {"token": "old-tok", "refresh_token": "rt-persist", "last_refresh": time.time(), "project_id": "proj-1"}

        refresh_calls = 0

        async def _fake_post(url: str, **kwargs: Any) -> _FakeResponse:
            nonlocal refresh_calls
            self.assertEqual(url, GOOGLE_OAUTH_TOKEN_URL)
            refresh_calls += 1
            return _FakeResponse(200, {"access_token": "new-tok-2"}, url=url)

        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=_fake_post)
        fake_client.stream = MagicMock(
            side_effect=lambda method, url, **kwargs: _FakeStreamCtx(_FakeResponse(401, text="Unauthorized", url=url))
        )

        with self.assertRaises(httpx.HTTPStatusError) as ctx:
            async for _ in engine.stream(
                "gemini-4-carbon-high",
                {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                uid,
                providers=[provider],
                is_committed=lambda: False,
                http_client=fake_client,
                users_root=self.users_root,
            ):
                pass
        self.assertEqual(ctx.exception.response.status_code, 401)
        self.assertEqual(refresh_calls, 1)

    async def test_driver_stream_does_not_retry_401_after_commit(self) -> None:
        from engines._gemini_shared import GeminiNonRetryableAPIError
        from engines.gemini_codeassist.auth import save_oauth_tokens
        from engines.gemini_codeassist.driver import GeminiCodeAssistEngine

        uid = "u_stream_401_committed"
        save_oauth_tokens(self.db, uid, "old-tok", refresh_token="rt-commit", last_refresh=time.time())
        engine = GeminiCodeAssistEngine()
        provider = {"token": "old-tok", "refresh_token": "rt-commit", "last_refresh": time.time(), "project_id": "proj-1"}

        sse = _sse_bytes([
            {"response": {"candidates": [{"content": {"parts": [{"text": "partial"}]}}]}},
            {"error": {"code": 401, "message": "Unauthenticated"}},
        ])
        fake_client = MagicMock()
        fake_client.post = AsyncMock()
        fake_client.stream = MagicMock(
            side_effect=lambda method, url, **kwargs: _FakeStreamCtx(_FakeResponse(200, chunks=sse, url=url))
        )

        with self.assertRaises(GeminiNonRetryableAPIError):
            async for _ in engine.stream(
                "gemini-4-carbon-high",
                {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                uid,
                providers=[provider],
                is_committed=lambda: True,
                http_client=fake_client,
                users_root=self.users_root,
            ):
                pass
        self.assertEqual(fake_client.post.await_count, 0)
        self.assertEqual(fake_client.stream.call_count, 1)

    async def test_orchestrator_stops_cascade_on_401_and_403(self) -> None:
        import echo_i18n
        from echo_orchestrator import Pipe
        from echo_state_manager import EchoStateManager

        for code in (401, 403):
            uid, cid, u_mid, a_mid = f"u_orch_{code}", f"c_orch_{code}", f"um_{code}", f"am_{code}"
            self._init_user_session(uid, cid)
            EchoStateManager(user_id=uid).save_engine_credentials(
                "gemini-codeassist",
                "pkce_ssh",
                {"refresh_token": "rt-orch", "token": "tok-orch", "project_id": "proj-orch"},
                enabled=True,
            )

            req = httpx.Request("POST", "https://example.invalid/v1internal:streamGenerateContent")
            err = httpx.HTTPStatusError(
                f"HTTP {code}",
                request=req,
                response=httpx.Response(code, request=req),
            )

            def _make_failing_stream(exc: httpx.HTTPStatusError) -> Any:
                async def _failing(*args: Any, **kwargs: Any) -> Any:
                    raise exc
                    yield  # pragma: no cover
                return _failing

            stream_mock = MagicMock(side_effect=_make_failing_stream(err))
            body = {
                "messages": [{"role": "user", "content": "Test", "id": u_mid, "timestamp": 1000}],
                "metadata": {"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
            }
            with patch("engines.gemini_codeassist.driver.GeminiCodeAssistEngine.stream", stream_mock):
                out = [
                    ch async for ch in Pipe().pipe(
                        body,
                        __user__={"id": uid},
                        __metadata__={"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
                    )
                ]

            expected = echo_i18n.t("echo.pipe.auth_api_error", "en", error=str(err))
            self.assertEqual(stream_mock.call_count, 1, f"Cascade inattendue sur HTTP {code}")
            self.assertTrue(
                any(isinstance(x, str) and x == expected for x in out),
                f"Message auth_api_error absent sur HTTP {code}: {out!r}",
            )


REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))


class _IsolatedIdentityMixin:
    """Isole ECHO_USERS_ROOT et les clés de chiffrement dans un répertoire temporaire."""

    def _enter_isolated_identity(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        users_root = str(Path(self._tmp_dir.name) / "users")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "ECHO_VAULT_ENCRYPTION_KEY": "test-vault-key-for-agy-diag-suite",
                "ECHO_AUTH_ENCRYPTION_KEY": "test-auth-key-for-agy-diag-suite",
            },
        )
        self._env_patch.start()
        self._attr_patches = [
            mock.patch.object(mod, "ECHO_USERS_ROOT", users_root)
            for mod in (echo_constants, echo_paths, echo_state_manager, echo_db_schema, engine_db)
        ]
        for p in self._attr_patches:
            p.start()

        self.user_id = "user_agy_diag_test"
        db_path = echo_paths.get_echo_identity_db_path(self.user_id)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_IDENTITY)

    def _exit_isolated_identity(self):
        for p in reversed(getattr(self, "_attr_patches", [])):
            p.stop()
        if hasattr(self, "_env_patch"):
            self._env_patch.stop()
        if hasattr(self, "_tmp_dir"):
            self._tmp_dir.cleanup()


class TestAgyHeadersAndDiagConstants(unittest.TestCase):
    """Vérifie la cohérence des constantes AGY/AI Studio et format_google_diag_headers."""

    def test_agy_and_aistudio_constants(self):
        self.assertEqual(
            echo_constants.ECHO_AGY_USER_AGENT,
            "antigravity/hub/2.38.0 "
            "(os_type=linux; arch=amd64; cl=1038183979; auth_method=personal_consumer; proxy_client=antigravity/2.10.0)",
        )
        self.assertEqual(echo_constants.ECHO_USER_AGENT, "antigravity/2.10.0")
        self.assertEqual(echo_constants.ECHO_CLIENT_METADATA["ideVersion"], "2.10.0")
        self.assertEqual(echo_constants.ECHO_AISTUDIO_API_CLIENT, "google-genai-sdk/1.0.0 gl-go/1.28.0")

    def test_format_google_diag_headers_and_client_delegation(self):
        mixed_headers = {
            "X-Cloudaicompanion-Trace-Id": " tr-123 ",
            "x-goog-sherlog-Link": " https://sherlog/abc ",
        }
        expected_mixed = " [trace_id=tr-123 | sherlog=https://sherlog/abc]"
        self.assertEqual(echo_constants.format_google_diag_headers(mixed_headers), expected_mixed)
        self.assertEqual(echo_gemini_client.EchoGeminiClient._format_google_diag_headers(mixed_headers), expected_mixed)

        trace_only = {"X-CloudAICompanion-Trace-ID": "tr-only"}
        self.assertEqual(echo_constants.format_google_diag_headers(trace_only), " [trace_id=tr-only]")
        self.assertEqual(
            echo_gemini_client.EchoGeminiClient._format_google_diag_headers(trace_only),
            " [trace_id=tr-only]",
        )

        sherlog_only = {"X-GOOG-SHERLOG-LINK": "https://sherlog/only"}
        self.assertEqual(echo_constants.format_google_diag_headers(sherlog_only), " [sherlog=https://sherlog/only]")
        self.assertEqual(
            echo_gemini_client.EchoGeminiClient._format_google_diag_headers(sherlog_only),
            " [sherlog=https://sherlog/only]",
        )

        for empty in ({}, None):
            self.assertEqual(echo_constants.format_google_diag_headers(empty), "")
            self.assertEqual(echo_gemini_client.EchoGeminiClient._format_google_diag_headers(empty), "")


class TestGeminiClientAuthHeaders(unittest.IsolatedAsyncioTestCase):
    """Vérifie l'isolation stricte des en-têtes dans EchoGeminiClient._get_auth_headers."""

    async def test_oauth2_personal_consumer_headers(self):
        headers = await echo_gemini_client.EchoGeminiClient._get_auth_headers(
            {"type": echo_constants.AUTH_METHOD_OAUTH2, "token": "tok-1"},
            is_agy=True,
        )
        self.assertEqual(headers["Authorization"], "Bearer tok-1")
        self.assertEqual(headers["User-Agent"], echo_constants.ECHO_AGY_USER_AGENT)
        self.assertNotIn("x-goog-user-project", headers)
        self.assertNotIn("x-goog-api-key", headers)

    async def test_oauth2_business_paygo_headers(self):
        headers = await echo_gemini_client.EchoGeminiClient._get_auth_headers(
            {
                "type": echo_constants.AUTH_METHOD_OAUTH2,
                "token": "tok-biz",
                "auth_mode": "business_agent_platform_paygo",
                "project_id": "proj-42",
            },
            is_agy=True,
        )
        self.assertEqual(headers["Authorization"], "Bearer tok-biz")
        self.assertEqual(headers["User-Agent"], echo_constants.ECHO_AGY_USER_AGENT)
        self.assertEqual(headers["x-goog-user-project"], "proj-42")
        self.assertNotIn("x-goog-api-key", headers)

    async def test_ai_studio_api_key_headers(self):
        headers = await echo_gemini_client.EchoGeminiClient._get_auth_headers(
            {"type": echo_constants.AUTH_METHOD_KEY_PRIMARY, "key": "AIzaTestKey"},
        )
        self.assertEqual(headers["x-goog-api-key"], "AIzaTestKey")
        self.assertEqual(headers["User-Agent"], echo_constants.ECHO_AISTUDIO_API_CLIENT)
        self.assertEqual(headers["x-goog-api-client"], echo_constants.ECHO_AISTUDIO_API_CLIENT)
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("x-goog-user-project", headers)


class TestAuthServiceDiagLogs(unittest.IsolatedAsyncioTestCase, _IsolatedIdentityMixin):
    """Vérifie la journalisation des en-têtes trace-id/sherlog et la remontée d'erreurs HTTP Code Assist."""

    def setUp(self) -> None:
        self._enter_isolated_identity()

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    async def test_fetch_user_quota_and_models_log_diag_headers(self):
        diag_headers = {
            "X-Cloudaicompanion-Trace-Id": "tr-auth-500",
            "x-goog-sherlog-Link": "https://sherlog/auth500",
        }

        def _build_client(hc_status: int, quota_status: int, models_status: int, onboard_status: int = 200):
            class _MockDiagClient:
                async def post(self, url, json=None, headers=None, timeout=None):
                    req = httpx.Request("POST", url, headers=headers or {})
                    if url.endswith(":loadCodeAssist"):
                        code = hc_status
                    elif url.endswith(":onboardUser"):
                        code = onboard_status
                    elif url.endswith(":retrieveUserQuotaSummary"):
                        code = quota_status
                    elif url.endswith(":fetchAvailableModels"):
                        code = models_status
                    else:
                        raise AssertionError(f"URL inattendue: {url}")
                    if code == 200:
                        return httpx.Response(200, json={}, request=req)
                    return httpx.Response(code, headers=diag_headers, json={"error": "upstream"}, request=req)

            return _MockDiagClient()

        db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        provider = {"token": "tok-diag", "project_id": "proj-diag"}

        for status_code in (500, 502):
            with self.subTest(status_code=status_code):
                # 1. Provisioning (:loadCodeAssist) journalise trace_id et sherlog
                hc_prov_client = _build_client(hc_status=status_code, quota_status=200, models_status=200)
                buf_hc = io.StringIO()
                with redirect_stdout(buf_hc):
                    await ca_auth.provision_google_account(db, "tok-hc", user_id=self.user_id, client=hc_prov_client)
                hc_out = buf_hc.getvalue()
                self.assertIn(f"loadCodeAssist HTTP {status_code}", hc_out)
                self.assertIn("trace_id=tr-auth-500", hc_out)
                self.assertIn("sherlog=https://sherlog/auth500", hc_out)

                # 2. Provisioning (:onboardUser) journalise trace_id et sherlog
                ob_prov_client = _build_client(
                    hc_status=200, quota_status=200, models_status=200, onboard_status=status_code
                )
                buf_ob = io.StringIO()
                with redirect_stdout(buf_ob):
                    await ca_auth.provision_google_account(db, "tok-ob", user_id=self.user_id, client=ob_prov_client)
                ob_out = buf_ob.getvalue()
                self.assertIn(f"onboardUser HTTP {status_code}", ob_out)
                self.assertIn("trace_id=tr-auth-500", ob_out)
                self.assertIn("sherlog=https://sherlog/auth500", ob_out)

                # 3. fetch_quota_snapshot remonte l'erreur HTTP sur retrieveUserQuotaSummary
                quota_client = _build_client(hc_status=200, quota_status=status_code, models_status=status_code)
                snap_q = await ca_quota.fetch_quota_snapshot(
                    db, self.user_id, provider=provider, force_refresh=True, client=quota_client
                )
                self.assertEqual(snap_q["quota_type"], "CODE_ASSIST")
                self.assertIn(f"HTTP {status_code}", snap_q.get("error", ""))

                # 4. fetch_quota_snapshot sur :loadCodeAssist 500 -> erreur remontée
                if status_code == 500:
                    hc_quota_client = _build_client(hc_status=500, quota_status=200, models_status=200)
                    snap_hc = await ca_quota.fetch_quota_snapshot(
                        db, self.user_id, provider=provider, force_refresh=True, client=hc_quota_client
                    )
                    self.assertEqual(snap_hc.get("error"), "loadCodeAssist HTTP 500")

    async def test_provision_retries_once_on_local_protocol_error_without_locking(self):
        db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        calls: list[str] = []

        class _ProtoRetryClient:
            async def post(self, url, json=None, headers=None, timeout=None):
                calls.append(url)
                if len(calls) == 1:
                    raise httpx.LocalProtocolError("H2 connection closed")
                req = httpx.Request("POST", url, headers=headers or {})
                return httpx.Response(200, json={"cloudaicompanionProject": {"id": "proj-retry"}}, request=req)

        with mock.patch.object(db, "lock_endpoint_url") as m_lock:
            pid, tier, _ = await ca_auth.provision_google_account(
                db, "tok-proto", user_id=self.user_id, client=_ProtoRetryClient()
            )
        self.assertEqual(pid, "proj-retry")
        self.assertEqual(tier, "standard-tier")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        m_lock.assert_not_called()

    async def test_provision_and_pkce_exchange_ineligible_diag_and_https_filter(self):
        from engines.gemini_codeassist import oauth_flow as ca_oauth

        db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)

        def _make_client(val_url: str, label: str, calls_log: Optional[list[str]] = None):
            class _DiagClient:
                async def post(self, url, data=None, json=None, headers=None, timeout=None):
                    if calls_log is not None:
                        calls_log.append(url)
                    req = httpx.Request("POST", url, headers=headers or {})
                    if url == ca_oauth.GOOGLE_OAUTH_TOKEN_URL:
                        return httpx.Response(200, json={"access_token": "tok-diag", "refresh_token": "rt-diag"}, request=req)
                    if url.endswith(":loadCodeAssist"):
                        return httpx.Response(
                            200,
                            json={
                                "ineligibleTiers": [
                                    {
                                        "reasonCode": "VALIDATION_REQUIRED",
                                        "reasonMessage": "Verify account",
                                        "validationUrl": val_url,
                                        "validationUrlLinkText": label,
                                    }
                                ]
                            },
                            request=req,
                        )
                    if url.endswith(":onboardUser"):
                        return httpx.Response(200, json={"done": True}, request=req)
                    raise AssertionError(f"URL inattendue: {url}")

            return _DiagClient()

        # Cas 1 : URL https:// valide -> court-circuit immédiat (1 seul loadCodeAssist, 0 onboardUser)
        meta_ok: dict[str, Any] = {}
        calls_ok: list[str] = []
        ok_client = _make_client("https://accounts.example.com/verify", "Verify now", calls_ok)
        with mock.patch.object(ca_oauth, "_get_global_client", AsyncMock(return_value=ok_client)), mock.patch.object(
            ca_oauth, "fetch_google_user_info", AsyncMock(return_value="u@example.com")
        ):
            ok, msg = await ca_oauth._exchange_and_persist_pkce(
                db, self.user_id, "code", "verifier", "http://localhost:1234/callback",
                lang="en", result_meta=meta_ok,
            )
        self.assertFalse(ok)
        self.assertIn("Verify account", msg)
        self.assertEqual(meta_ok.get("action_url"), "https://accounts.example.com/verify")
        self.assertEqual(meta_ok.get("action_label"), "Verify now")
        self.assertEqual(sum(1 for u in calls_ok if u.endswith(":loadCodeAssist")), 1)
        self.assertEqual(sum(1 for u in calls_ok if u.endswith(":onboardUser")), 0)

        # Cas 2 : URL non-https:// strictement rejetée
        diag_bad: dict[str, Any] = {}
        bad_client = _make_client("javascript:alert(1)", "Evil")
        await ca_auth.provision_google_account(db, "tok-bad", user_id=self.user_id, client=bad_client, diag_out=diag_bad)
        self.assertEqual(diag_bad.get("reason_code"), "VALIDATION_REQUIRED")
        self.assertNotIn("action_url", diag_bad)
        self.assertNotIn("action_label", diag_bad)

        meta_bad: dict[str, Any] = {}
        with mock.patch.object(ca_oauth, "_get_global_client", AsyncMock(return_value=bad_client)), mock.patch.object(
            ca_oauth, "fetch_google_user_info", AsyncMock(return_value="u@example.com")
        ):
            ok2, _ = await ca_oauth._exchange_and_persist_pkce(
                db, self.user_id, "code", "verifier", "http://localhost:1234/callback",
                lang="en", result_meta=meta_bad,
            )
        self.assertFalse(ok2)
        self.assertNotIn("action_url", meta_bad)
        self.assertNotIn("action_label", meta_bad)

    async def test_provision_onboard_repost_when_done_false_without_name(self):
        db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        ob_calls = 0

        class _RepostClient:
            async def post(self, url, json=None, headers=None, timeout=None):
                nonlocal ob_calls
                req = httpx.Request("POST", url, headers=headers or {})
                if url.endswith(":loadCodeAssist"):
                    return httpx.Response(200, json={}, request=req)
                if url.endswith(":onboardUser"):
                    ob_calls += 1
                    if ob_calls < 3:
                        return httpx.Response(200, json={"done": False}, request=req)
                    return httpx.Response(
                        200,
                        json={"done": True, "response": {"cloudaicompanionProject": {"id": "proj-repost"}}},
                        request=req,
                    )
                raise AssertionError(f"URL inattendue: {url}")

        with mock.patch.object(ca_auth.asyncio, "sleep", AsyncMock()) as m_sleep:
            pid, _, _ = await ca_auth.provision_google_account(
                db, "tok-repost", user_id=self.user_id, client=_RepostClient()
            )
        self.assertEqual(pid, "proj-repost")
        self.assertEqual(ob_calls, 3)
        self.assertEqual(m_sleep.await_count, 2)
        m_sleep.assert_awaited_with(3)

    async def test_provision_onboard_no_project_continues_to_next_mirror(self):
        db = engine_db.EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=echo_paths.ECHO_USERS_ROOT)
        seen_mirrors: list[str] = []

        class _MirrorClient:
            async def post(self, url, json=None, headers=None, timeout=None):
                req = httpx.Request("POST", url, headers=headers or {})
                if url.endswith(":loadCodeAssist"):
                    seen_mirrors.append(url.split(":")[0] + ":" + url.split(":")[1])
                    return httpx.Response(200, json={}, request=req)
                if url.endswith(":onboardUser"):
                    if "mirror1.invalid" in url:
                        return httpx.Response(200, json={"done": True}, request=req)
                    return httpx.Response(
                        200,
                        json={"done": True, "response": {"cloudaicompanionProject": "proj-m2"}},
                        request=req,
                    )
                raise AssertionError(f"URL inattendue: {url}")

        mirrors = ["https://mirror1.invalid/v1internal", "https://mirror2.invalid/v1internal"]
        with mock.patch.object(ca_auth, "AGY_BASE_URLS", mirrors):
            pid, _, _ = await ca_auth.provision_google_account(
                db, "tok-mirror", user_id=self.user_id, client=_MirrorClient()
            )
        self.assertEqual(pid, "proj-m2")
        self.assertEqual(len(seen_mirrors), 2)


if __name__ == "__main__":
    unittest.main()
