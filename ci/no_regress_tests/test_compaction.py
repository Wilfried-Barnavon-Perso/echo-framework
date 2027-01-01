# -*- coding: utf-8 -*-
"""Tests unitaires pour la compaction manuelle (/compact), prepare_compaction_context et guides."""

import asyncio
import contextlib
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import sqlite3
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
CHAT_ACTIONS_PATH = (
    REPO_ROOT
    / "16-docker-echo-webui"
    / "backend"
    / "echo_server"
    / "echo"
    / "routers"
    / "chat_actions.py"
)
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from fastapi import HTTPException  # noqa: E402

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from echo_constants import (  # noqa: E402
    COMPACTION_MIN_TURNS_REQUIRED,
    COMPACTION_TARGET_CONTEXT_PCT,
    COMPACTION_TRIGGER_THRESHOLD_PCT,
    ECHO_MAX_CONTEXT_SIZE,
)
import echo_core  # noqa: E402
from echo_core import EchoCompactionEngine  # noqa: E402
from echo_db_schema import DB_KIND_SESSION, ensure_db  # noqa: E402
from engines import EchoEngineRouter  # noqa: E402
import echo_paths  # noqa: E402
from echo_prompts import CONTEXT_COMPACTION_ACK_MESSAGE  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


from echo_tool_guides import EchoToolGuidesManager  # noqa: E402
from echo_constants import (  # noqa: E402
    ECHO_COMPACTION_CHECKPOINT_VERSION,
    ECHO_COMPACTION_MAX_CHECKPOINTS,
    normalize_checkpoint_payload,
    prune_checkpoint_payload,
)
from echo_session_gc import DeadSet, purge_dead_set  # noqa: E402


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _make_state_mgr(
    last_stats=None,
    context_checkpoint=None,
):
    sm = mock.MagicMock()
    sm.get_last_context_stats.return_value = last_stats
    sm.get_session_setting.side_effect = (
        lambda key: json.dumps(context_checkpoint)
        if key == "context_checkpoint" and context_checkpoint is not None
        else None
    )
    sm.get_shadow.return_value = None
    return sm


def _load_chat_actions_module():
    """Charge chat_actions.py avec des stubs isolés pour sqlalchemy et open_webui.*."""
    stub_names = [
        "sqlalchemy",
        "sqlalchemy.ext",
        "sqlalchemy.ext.asyncio",
        "open_webui",
        "echo_server.echo",
        "echo_server.echo.chat_windowing",
        "echo_server.echo.http_utils",
        "echo_server.echo.runtime",
        "open_webui.internal",
        "open_webui.internal.db",
        "open_webui.models",
        "open_webui.models.chat_messages",
        "open_webui.models.chats",
    ]
    saved = {name: sys.modules.get(name) for name in stub_names}

    def _pkg(name):
        mod = types.ModuleType(name)
        mod.__path__ = []
        return mod

    try:
        for pkg_name in (
            "sqlalchemy",
            "sqlalchemy.ext",
            "open_webui",
            "echo_server.echo",
            "open_webui.internal",
            "open_webui.models",
        ):
            sys.modules[pkg_name] = _pkg(pkg_name)

        sa_async = types.ModuleType("sqlalchemy.ext.asyncio")
        sa_async.AsyncSession = object
        sys.modules["sqlalchemy.ext.asyncio"] = sa_async

        chat_win = types.ModuleType("echo_server.echo.chat_windowing")
        chat_win.extract_older_window_slice = lambda *a, **kw: {}
        sys.modules["echo_server.echo.chat_windowing"] = chat_win

        http_utils = types.ModuleType("echo_server.echo.http_utils")
        http_utils.get_echo_verified_user = lambda: None
        http_utils.resolve_api_lang = lambda request, user: "fr"
        http_utils.resolve_authorized_chat_owner = mock.AsyncMock()
        sys.modules["echo_server.echo.http_utils"] = http_utils

        runtime_mod = types.ModuleType("echo_server.echo.runtime")
        runtime_mod.ensure_echo_sys_path = lambda: None
        sys.modules["echo_server.echo.runtime"] = runtime_mod

        db_mod = types.ModuleType("open_webui.internal.db")
        db_mod.get_async_session = lambda: None
        sys.modules["open_webui.internal.db"] = db_mod

        cm_mod = types.ModuleType("open_webui.models.chat_messages")
        cm_mod.ChatMessages = SimpleNamespace()
        sys.modules["open_webui.models.chat_messages"] = cm_mod

        chats_mod = types.ModuleType("open_webui.models.chats")
        chats_mod.Chats = SimpleNamespace(get_chat_by_id=mock.AsyncMock(return_value=None))
        chats_mod.is_channel_chat = lambda meta: bool((meta or {}).get("is_channel"))
        sys.modules["open_webui.models.chats"] = chats_mod

        spec = importlib.util.spec_from_file_location("echo_test_chat_actions", CHAT_ACTIONS_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, http_utils, chats_mod
    finally:
        for name, prev in saved.items():
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev


class TestPrepareCompactionContext(unittest.IsolatedAsyncioTestCase):
    async def test_manual_thresholds_and_trailing_users(self) -> None:
        exact_20_pct = int(ECHO_MAX_CONTEXT_SIZE * COMPACTION_TARGET_CONTEXT_PCT)
        self.assertEqual(exact_20_pct, 209715)

        sm_none = _make_state_mgr(last_stats=None)
        res_none = await EchoCompactionEngine.prepare_compaction_context(
            "u1",
            "c1",
            trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
            strict_above=True,
            messages=None,
            state_mgr=sm_none,
        )
        self.assertFalse(res_none["eligible"])
        self.assertFalse(res_none["has_stats"])

        sm_exact = _make_state_mgr(last_stats={"promptTokenCount": exact_20_pct})
        res_exact = await EchoCompactionEngine.prepare_compaction_context(
            "u1",
            "c1",
            trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
            strict_above=True,
            messages=None,
            state_mgr=sm_exact,
        )
        self.assertFalse(res_exact["eligible"])
        self.assertEqual(res_exact["current_tokens"], exact_20_pct)

        branch = [
            {"id": "u1", "role": "user", "content": "Tour 1"},
            {"id": "a1", "role": "assistant", "content": "Réponse 1"},
            {"id": "u2", "role": "user", "content": "Question pendante"},
        ]
        sm_above = _make_state_mgr(
            last_stats={"promptTokenCount": exact_20_pct + 1, "last_turn_msg_id": "u1"}
        )
        with mock.patch.object(
            EchoCompactionEngine,
            "load_active_branch_messages",
            new=mock.AsyncMock(return_value=branch),
        ):
            res_above = await EchoCompactionEngine.prepare_compaction_context(
                "u1",
                "c1",
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
                messages=None,
                state_mgr=sm_above,
            )
        self.assertTrue(res_above["eligible"])
        self.assertEqual(res_above["current_tokens"], exact_20_pct + 1)
        self.assertEqual([m["id"] for m in res_above["past_messages"]], ["u1", "a1"])
        self.assertIsNone(res_above["incoming_msg"])

    async def test_manual_defensive_recalc_drops_below_threshold(self) -> None:
        exact_20_pct = int(ECHO_MAX_CONTEXT_SIZE * COMPACTION_TARGET_CONTEXT_PCT)
        branch = [
            {"id": "u1", "role": "user", "content": "Court"},
            {"id": "a1", "role": "assistant", "content": "Réponse"},
        ]
        sm = _make_state_mgr(
            last_stats={"promptTokenCount": exact_20_pct + 5000, "last_turn_msg_id": "deleted_turn"}
        )
        with mock.patch.object(
            EchoCompactionEngine,
            "load_active_branch_messages",
            new=mock.AsyncMock(return_value=branch),
        ):
            res = await EchoCompactionEngine.prepare_compaction_context(
                "u1",
                "c1",
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
                messages=None,
                state_mgr=sm,
            )
        self.assertFalse(res["eligible"])
        self.assertLessEqual(res["current_tokens"], exact_20_pct)
        sm.save_context_stats.assert_called_once()
        saved_stats = sm.save_context_stats.call_args[0][0]
        self.assertEqual(saved_stats["promptTokenCount"], res["current_tokens"])
        self.assertEqual(saved_stats["last_turn_msg_id"], "u1")

    async def test_auto_threshold_exact_and_merge_trailing_users(self) -> None:
        exact_60_pct = int(ECHO_MAX_CONTEXT_SIZE * COMPACTION_TRIGGER_THRESHOLD_PCT)
        branch = [
            {"id": "u1", "role": "user", "content": "Tour 1"},
            {"id": "a1", "role": "assistant", "content": "Réponse 1"},
            {"id": "u2", "role": "user", "content": "Premier bout"},
            {"id": "u3", "role": "user", "content": "Deuxième bout"},
        ]
        input_messages = [
            {"role": "user", "content": "Tour 1"},
            {"role": "assistant", "content": "Réponse 1"},
            {"role": "user", "content": "Premier bout"},
            {"role": "user", "content": "Deuxième bout"},
        ]
        sm = _make_state_mgr(
            last_stats={"promptTokenCount": exact_60_pct, "last_turn_msg_id": "u1"}
        )
        with mock.patch.object(
            EchoCompactionEngine,
            "load_active_branch_messages",
            new=mock.AsyncMock(return_value=branch),
        ):
            res = await EchoCompactionEngine.prepare_compaction_context(
                "u1",
                "c1",
                trigger_pct=COMPACTION_TRIGGER_THRESHOLD_PCT,
                strict_above=False,
                messages=input_messages,
                state_mgr=sm,
            )
        self.assertTrue(res["eligible"])
        self.assertEqual(res["current_tokens"], exact_60_pct)
        self.assertEqual([m["id"] for m in res["past_messages"]], ["u1", "a1"])
        self.assertEqual(
            res["incoming_msg"],
            {"role": "user", "content": "Premier bout\n\nDeuxième bout"},
        )


class TestComputeAdaptivePivotSSOT(unittest.TestCase):
    def test_ssot_budgets_preserved_above_20_pct(self) -> None:
        turn_count = max(COMPACTION_MIN_TURNS_REQUIRED + 2, 10)
        turns = [
            {"user_msg_id": f"u_{i}", "tokens_est": 25000}
            for i in range(turn_count)
        ]
        plan = EchoCompactionEngine.compute_adaptive_pivot(turns=turns)
        self.assertTrue(plan["eligible"])
        self.assertEqual(plan["target_total_tokens"], 209715)
        self.assertEqual(plan["compressed_budget_tokens"], 65535)
        self.assertEqual(plan["kept_budget_tokens"], 144179)


class TestPostCompactChatEndpoint(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod, cls.http_utils, cls.chats_mod = _load_chat_actions_module()

    async def test_rejects_local_temporary_chat(self) -> None:
        req = SimpleNamespace(headers={})
        user = SimpleNamespace(id="u1")
        with self.assertRaises(HTTPException) as ctx:
            await self.mod.post_compact_chat("local:123", request=req, user=user)
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_rejects_channel_and_partner_chat(self) -> None:
        req = SimpleNamespace(headers={})
        user = SimpleNamespace(id="u1")
        for meta in ({"is_channel": True}, {"is_channel_partner": True}):
            with mock.patch.object(
                self.mod,
                "resolve_authorized_chat_owner",
                new=mock.AsyncMock(return_value=("u1", None, SimpleNamespace(meta=meta))),
            ):
                with self.assertRaises(HTTPException) as ctx:
                    await self.mod.post_compact_chat("chat_ch", request=req, user=user)
                self.assertEqual(ctx.exception.status_code, 400)

    async def test_rejects_concurrent_lock_with_409(self) -> None:
        req = SimpleNamespace(headers={})
        user = SimpleNamespace(id="u1")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_prepare(*args, **kwargs):
            entered.set()
            await release.wait()
            return {"eligible": False, "current_tokens": 0}

        with mock.patch.object(
            self.mod,
            "resolve_authorized_chat_owner",
            new=mock.AsyncMock(return_value=("u1", None, SimpleNamespace(meta={}))),
        ), mock.patch.object(
            self.mod,
            "wait_for_chat_clone",
            new=mock.AsyncMock(),
        ), mock.patch.object(
            self.mod,
            "ensure_echo_session_environment",
        ), mock.patch.object(
            self.mod.EchoCompactionEngine,
            "prepare_compaction_context",
            side_effect=slow_prepare,
        ), mock.patch.object(
            self.mod,
            "t",
            side_effect=lambda key, lang, **kw: key,
        ):
            t1 = asyncio.create_task(self.mod.post_compact_chat("chat_lock", request=req, user=user))
            await entered.wait()
            with self.assertRaises(HTTPException) as ctx:
                await self.mod.post_compact_chat("chat_lock", request=req, user=user)
            self.assertEqual(ctx.exception.status_code, 409)
            release.set()
            res1 = await t1
            self.assertFalse(res1["ok"])
        self.assertNotIn("chat_lock", self.mod._COMPACT_CHAT_LOCKS)

    async def test_below_and_above_threshold_responses(self) -> None:
        req = SimpleNamespace(headers={})
        user = SimpleNamespace(id="u1")

        with mock.patch.object(
            self.mod,
            "resolve_authorized_chat_owner",
            new=mock.AsyncMock(return_value=("u1", None, SimpleNamespace(meta={}))),
        ), mock.patch.object(
            self.mod,
            "wait_for_chat_clone",
            new=mock.AsyncMock(),
        ), mock.patch.object(
            self.mod,
            "ensure_echo_session_environment",
        ), mock.patch.object(
            self.mod.EchoCompactionEngine,
            "prepare_compaction_context",
            new=mock.AsyncMock(return_value={"eligible": False, "current_tokens": 104858}),
        ), mock.patch.object(
            self.mod,
            "t",
            side_effect=lambda key, lang, **kw: f"{key}:{kw.get('pct')}/{kw.get('threshold')}",
        ):
            below = await self.mod.post_compact_chat("chat_ok", request=req, user=user)
        self.assertFalse(below["ok"])
        self.assertEqual(below["current_pct"], 10.0)
        self.assertEqual(below["threshold_pct"], 20.0)

        with mock.patch.object(
            self.mod,
            "resolve_authorized_chat_owner",
            new=mock.AsyncMock(return_value=("u1", None, SimpleNamespace(meta={}))),
        ), mock.patch.object(
            self.mod,
            "wait_for_chat_clone",
            new=mock.AsyncMock(),
        ), mock.patch.object(
            self.mod,
            "ensure_echo_session_environment",
        ), mock.patch.object(
            self.mod.EchoCompactionEngine,
            "prepare_compaction_context",
            new=mock.AsyncMock(
                return_value={
                    "eligible": True,
                    "current_tokens": 314573,
                    "past_messages": [{"id": "u1", "role": "user", "content": "hi"}],
                }
            ),
        ), mock.patch.object(
            self.mod,
            "clamp_model",
            return_value="MODEL_PROMETHEUS",
        ), mock.patch.object(
            self.mod.EchoCompactionEngine,
            "execute_compaction",
            new=mock.AsyncMock(
                return_value={
                    "ok": True,
                    "compaction_count": 1,
                    "compacted_turns": 4,
                    "keep_recent_turns": 2,
                }
            ),
        ):
            above = await self.mod.post_compact_chat("chat_ok", request=req, user=user)
        self.assertTrue(above["ok"])
        self.assertEqual(above["current_pct"], 30.0)
        self.assertEqual(above["threshold_pct"], 20.0)
        self.assertEqual(above["compaction_count"], 1)

    async def test_waits_for_clone_and_ensures_session_env_before_prepare(self) -> None:
        req = SimpleNamespace(headers={})
        user = SimpleNamespace(id="u1")
        call_order = []

        async def _fake_wait(cid: str) -> None:
            call_order.append(("wait_for_chat_clone", cid))

        def _fake_ensure(uid: str, cid: str) -> None:
            call_order.append(("ensure_echo_session_environment", uid, cid))

        async def _fake_prepare(**kwargs):
            call_order.append(("prepare_compaction_context", kwargs.get("user_id"), kwargs.get("chat_id")))
            return {"eligible": False, "current_tokens": 1000}

        with mock.patch.object(
            self.mod,
            "resolve_authorized_chat_owner",
            new=mock.AsyncMock(return_value=("owner_u1", None, SimpleNamespace(meta={}))),
        ), mock.patch.object(
            self.mod,
            "wait_for_chat_clone",
            side_effect=_fake_wait,
        ), mock.patch.object(
            self.mod,
            "ensure_echo_session_environment",
            side_effect=_fake_ensure,
        ), mock.patch.object(
            self.mod.EchoCompactionEngine,
            "prepare_compaction_context",
            side_effect=_fake_prepare,
        ), mock.patch.object(
            self.mod,
            "t",
            side_effect=lambda key, lang, **kw: key,
        ):
            res = await self.mod.post_compact_chat("chat_cloned", request=req, user=user)

        self.assertFalse(res["ok"])
        self.assertEqual(
            call_order,
            [
                ("wait_for_chat_clone", "chat_cloned"),
                ("ensure_echo_session_environment", "owner_u1", "chat_cloned"),
                ("prepare_compaction_context", "owner_u1", "chat_cloned"),
            ],
        )


class TestToolGuidesCompactResolution(unittest.TestCase):
    def test_guides_resolve_on_compact_keywords(self) -> None:
        EchoToolGuidesManager._GUIDES_CACHE = None
        EchoToolGuidesManager._TOOL_TO_DOMAIN = None
        EchoToolGuidesManager._GUIDES_MTIME_SIG = None

        for kw in ("compact", "compacter"):
            resolved = EchoToolGuidesManager.resolve_guides(
                objective=f"Comment utiliser /{kw} sur la jauge de contexte ?",
                max_preloaded=4,
            )
            self.assertIn('domain_id="echo_ui_guide"', resolved)
            self.assertIn('domain_id="visual_and_system_metrics"', resolved)


class TestCompactionFunctionalSQLite(unittest.IsolatedAsyncioTestCase):
    """Tests fonctionnels bout-en-bout sur une vraie base SQLite session.db temporaire."""

    @staticmethod
    def _build_heavy_branch(num_turns: int = 4, chars_per_turn: int = 224_000):
        half = chars_per_turn // 2
        branch = []
        for idx in range(1, num_turns + 1):
            branch.append({"id": f"u{idx}", "role": "user", "content": f"U{idx}:" + ("x" * half)})
            branch.append({"id": f"a{idx}", "role": "assistant", "content": f"A{idx}:" + ("y" * half)})
        return branch

    @contextlib.contextmanager
    def _sqlite_compaction_env(self, branch, distillation_side_effect):
        user_id = "u_func"
        chat_id = "c_func"
        ws_events = []

        class _SpyWindowManager:
            async def broadcast_to_chat(self, uid: str, cid: str, event: dict) -> None:
                ws_events.append({"user_id": uid, "chat_id": cid, **event})

        wm_instance = _SpyWindowManager()
        wm_stub = types.ModuleType("echo_window_manager")
        wm_stub.get_window_manager = lambda: wm_instance

        # Sauvegarde/restauration ciblée sur la seule clé echo_window_manager pour éviter
        # que mock.patch.dict(sys.modules, ...) n'évince les sous-modules engines.* chargés dynamiquement.
        _prev_wm = sys.modules.get("echo_window_manager")
        sys.modules["echo_window_manager"] = wm_stub
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = os.path.join(tmpdir, user_id, "chats", chat_id, "session.db")
                ensure_db(db_path, DB_KIND_SESSION)

                async def _fake_router_call(_self, user_id_arg, cand_model, cand_payload, **kwargs):
                    out = distillation_side_effect(
                        user_id=user_id_arg,
                        target_model=cand_model,
                        payload=cand_payload,
                        **kwargs,
                    )
                    if asyncio.iscoroutine(out):
                        out = await out
                    if isinstance(out, str):
                        return {"candidates": [{"content": {"parts": [{"text": out}]}}]}
                    return out

                with (
                    mock.patch.object(echo_paths, "ECHO_USERS_ROOT", tmpdir),
                    mock.patch.object(echo_paths, "get_echo_db_path", return_value=db_path),
                    mock.patch.object(echo_core, "get_echo_db_path", return_value=db_path),
                    mock.patch.object(
                        EchoCompactionEngine,
                        "load_active_branch_messages",
                        new=mock.AsyncMock(return_value=branch),
                    ),
                    mock.patch.object(
                        EchoEngineRouter,
                        "resolve_binding",
                        return_value=(object(), SimpleNamespace(max_output_tokens=65536), {}),
                    ),
                    mock.patch.object(
                        EchoEngineRouter,
                        "call",
                        new=_fake_router_call,
                    ),
                ):
                    sm = EchoStateManager(user_id=user_id, chat_id=chat_id)
                    sm.save_context_stats(
                        {
                            "promptTokenCount": 280000,
                            "totalTokenCount": 280000,
                            "cachedContentTokenCount": 250000,
                            "candidatesTokenCount": 4000,
                            "last_turn_msg_id": "u4",
                        }
                    )
                    yield user_id, chat_id, sm, ws_events
        finally:
            if _prev_wm is None:
                sys.modules.pop("echo_window_manager", None)
            else:
                sys.modules["echo_window_manager"] = _prev_wm

    async def test_full_manual_compaction_pipeline_sqlite_and_ws_events(self) -> None:
        branch = self._build_heavy_branch()
        metadata = {"_echo_model_policy": "AUTO:MODEL_ATHENA"}

        with self._sqlite_compaction_env(
            branch,
            distillation_side_effect=lambda **kwargs: "### 1. Objectif Directeur\nSynthèse test",
        ) as (user_id, chat_id, sm, ws_events):
            prep = await EchoCompactionEngine.prepare_compaction_context(
                user_id,
                chat_id,
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
            )
            self.assertTrue(prep["eligible"])

            res = await EchoCompactionEngine.execute_compaction(
                user_id,
                chat_id,
                past_messages=prep["past_messages"],
                incoming_user_msg=prep["incoming_msg"],
                metadata=metadata,
                lang="fr",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["compaction_count"], 1)

            # Vérification de la séquence ordonnée des événements WebSocket
            status_seq = [
                (
                    ev["type"],
                    ev["payload"].get("stage"),
                    ev["payload"].get("active"),
                    ev["payload"].get("model"),
                )
                for ev in ws_events
            ]
            self.assertEqual(
                status_seq,
                [
                    ("echo_compaction_status", "preparing", True, None),
                    ("echo_compaction_status", "distilling", True, "MODEL_PROMETHEUS"),
                    ("echo_compaction_status", "sealing", True, "MODEL_PROMETHEUS"),
                    ("echo_context_checkpoint", None, None, None),
                    ("echo_compaction_status", "done", False, None),
                ],
            )

            # Vérification de la persistance SQLite réelle via un EchoStateManager neuf
            sm_fresh = EchoStateManager(user_id=user_id, chat_id=chat_id)
            raw_ckpt = sm_fresh.get_session_setting("context_checkpoint")
            self.assertIsNotNone(raw_ckpt)
            ckpt = json.loads(raw_ckpt)
            self.assertTrue(ckpt.get("pivot_msg_id"))
            self.assertIn('<artifact id="AEC_context_checkpoint"', ckpt.get("summary_xml", ""))

            stats = sm_fresh.get_last_context_stats()
            self.assertLess(stats["promptTokenCount"], 209715)
            self.assertEqual(stats["cachedContentTokenCount"], 0)
            self.assertEqual(stats["candidatesTokenCount"], 0)
            self.assertEqual(stats["compaction_count"], 1)

            prev_stats = sm_fresh.get_previous_context_stats()
            self.assertEqual(prev_stats.get("totalTokenCount"), 280000)
            self.assertEqual(prev_stats.get("cachedContentTokenCount"), 250000)

            resources = sm_fresh.get_resources(resource_type="aec_event")
            self.assertTrue(any(r.get("name") == "context_compaction" for r in resources))

            # Vérification de resolve_active_window sur l'historique étendu d'un nouveau tour
            extended_history = list(branch) + [{"id": "u5", "role": "user", "content": "suite"}]
            prefix_contents, cut_msg_idx = EchoCompactionEngine.resolve_active_window(
                extended_history,
                ckpt,
                branch_messages=extended_history,
            )
            self.assertEqual(len(prefix_contents), 2)
            self.assertIn('<artifact id="AEC_context_checkpoint"', prefix_contents[0]["parts"][0]["text"])
            self.assertEqual(prefix_contents[1]["parts"][0]["text"], CONTEXT_COMPACTION_ACK_MESSAGE)
            self.assertGreater(cut_msg_idx, 0)

            # Vérification que le seuil > 20% n'est plus franchi après compaction
            prep_after = await EchoCompactionEngine.prepare_compaction_context(
                user_id,
                chat_id,
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
            )
            self.assertFalse(prep_after["eligible"])

    async def test_cascade_fallback_emits_updated_model_status(self) -> None:
        branch = self._build_heavy_branch()
        metadata = {"_echo_model_policy": "AUTO:MODEL_ATHENA"}

        async def _distill_with_fallback(**kwargs):
            if kwargs.get("target_model") == "MODEL_PROMETHEUS":
                raise RuntimeError("Prometheus indisponible")
            return "### 1. Objectif Directeur\nFallback Apollo"

        with self._sqlite_compaction_env(
            branch,
            distillation_side_effect=_distill_with_fallback,
        ) as (user_id, chat_id, _sm, ws_events):
            prep = await EchoCompactionEngine.prepare_compaction_context(
                user_id,
                chat_id,
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
            )
            self.assertTrue(prep["eligible"])

            res = await EchoCompactionEngine.execute_compaction(
                user_id,
                chat_id,
                past_messages=prep["past_messages"],
                incoming_user_msg=prep["incoming_msg"],
                metadata=metadata,
                lang="fr",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["model_used"], "MODEL_APOLLO")

            status_events = [
                (ev["payload"]["stage"], ev["payload"]["model"], ev["payload"]["active"])
                for ev in ws_events
                if ev["type"] == "echo_compaction_status"
            ]
            self.assertEqual(
                status_events,
                [
                    ("preparing", None, True),
                    ("distilling", "MODEL_PROMETHEUS", True),
                    ("distilling", "MODEL_APOLLO", True),
                    ("sealing", "MODEL_APOLLO", True),
                    ("done", None, False),
                ],
            )

    async def test_failed_distillation_always_clears_status_via_finally(self) -> None:
        branch = self._build_heavy_branch()
        metadata = {"_echo_model_policy": "AUTO:MODEL_ATHENA"}

        with self._sqlite_compaction_env(
            branch,
            distillation_side_effect=lambda **kwargs: "",
        ) as (user_id, chat_id, _sm, ws_events):
            prep = await EchoCompactionEngine.prepare_compaction_context(
                user_id,
                chat_id,
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
            )
            self.assertTrue(prep["eligible"])

            res = await EchoCompactionEngine.execute_compaction(
                user_id,
                chat_id,
                past_messages=prep["past_messages"],
                incoming_user_msg=prep["incoming_msg"],
                metadata=metadata,
                lang="fr",
            )
            self.assertFalse(res["ok"])
            self.assertGreaterEqual(len(ws_events), 2)
            last_event = ws_events[-1]
            self.assertEqual(last_event["type"], "echo_compaction_status")
            self.assertFalse(last_event["payload"]["active"])
            self.assertEqual(last_event["payload"]["stage"], "done")


class TestCompactionCheckpointsV2(unittest.TestCase):
    """Couvre la normalisation v1->v2, l'élagage fork/GC, la purge anti-fuite racine et la lecture sans DB fantôme."""

    def test_normalize_v1_to_v2(self) -> None:
        v1 = {
            "version": 1,
            "compaction_count": 3,
            "pivot_turn_idx": 12,
            "pivot_msg_id": "m_pivot_3",
            "head_last_msg_id": "m_head_3",
            "keep_recent_turns": 4,
            "tail_anchor_ids": ["m_t1", "m_t2"],
            "summary_md": "Résumé v1",
            "summary_xml": '<artifact id="AEC_context_checkpoint">v1</artifact>',
            "checkpoint_tokens": 420,
            "tail_tokens_est": 180,
            "created_at": 1700000300,
        }
        res = normalize_checkpoint_payload(json.dumps(v1))
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res["version"], ECHO_COMPACTION_CHECKPOINT_VERSION)
        self.assertEqual(res["summary_md"], "Résumé v1")
        self.assertEqual(len(res["checkpoints"]), 1)
        entry = res["checkpoints"][0]
        self.assertEqual(entry["checkpoint_id"], "ckpt_3_1700000300")
        self.assertEqual(entry["pivot_msg_id"], "m_pivot_3")
        self.assertEqual(entry["head_last_msg_id"], "m_head_3")
        self.assertEqual(entry["tail_anchor_ids"], ["m_t1", "m_t2"])
        self.assertIsNone(normalize_checkpoint_payload("not-json{"))
        self.assertIsNone(normalize_checkpoint_payload(None))

    def test_normalize_sorts_and_caps_max_checkpoints(self) -> None:
        total = ECHO_COMPACTION_MAX_CHECKPOINTS + 10
        raw_list = [
            {
                "compaction_count": total - i,
                "pivot_turn_idx": (total - i) * 2,
                "pivot_msg_id": f"m_{total - i}",
                "created_at": 1700000000 + (total - i) * 10,
            }
            for i in range(total)
        ]
        res = normalize_checkpoint_payload({"version": 2, "checkpoints": raw_list})
        self.assertIsNotNone(res)
        assert res is not None
        ckpts = res["checkpoints"]
        self.assertEqual(len(ckpts), ECHO_COMPACTION_MAX_CHECKPOINTS)
        # Vérifie le tri chronologique croissant et la conservation des plus récents
        self.assertEqual(ckpts[0]["compaction_count"], 11)
        self.assertEqual(ckpts[-1]["compaction_count"], total)

    def test_prune_for_partial_fork_and_root_summary_invalidation(self) -> None:
        payload = {
            "version": 2,
            "compaction_count": 2,
            "pivot_turn_idx": 10,
            "pivot_msg_id": "m2",
            "head_last_msg_id": "h2",
            "tail_anchor_ids": ["t2"],
            "summary_md": "Résumé contaminé par m2",
            "summary_xml": "<artifact>Résumé contaminé par m2</artifact>",
            "checkpoint_tokens": 500,
            "tail_tokens_est": 250,
            "created_at": 200,
            "checkpoints": [
                {
                    "checkpoint_id": "ckpt_1_100",
                    "compaction_count": 1,
                    "pivot_turn_idx": 4,
                    "pivot_msg_id": "m1",
                    "head_last_msg_id": "h1",
                    "created_at": 100,
                },
                {
                    "checkpoint_id": "ckpt_2_200",
                    "compaction_count": 2,
                    "pivot_turn_idx": 10,
                    "pivot_msg_id": "m2",
                    "head_last_msg_id": "h2",
                    "created_at": 200,
                },
            ],
        }
        # Si cutoff_ts < created_at racine, le summary_xml racine agrège du post-fork -> None
        self.assertIsNone(
            prune_checkpoint_payload(payload, cutoff_ts=150, live_msg_ids={"m1", "m2"})
        )
        # Si cutoff_ts >= created_at racine mais m2/h2 absents de live_msg_ids, ckpt_2 est élagué
        # et summary_md / summary_xml racine DOIVENT être purgés et réalignés sur ckpt_1
        pruned = prune_checkpoint_payload(payload, cutoff_ts=250, live_msg_ids={"m1", "h1"})
        self.assertIsNotNone(pruned)
        assert pruned is not None
        self.assertEqual(len(pruned["checkpoints"]), 1)
        self.assertEqual(pruned["checkpoints"][0]["pivot_msg_id"], "m1")
        self.assertEqual(pruned["summary_md"], "")
        self.assertEqual(pruned["summary_xml"], "")
        self.assertEqual(pruned["checkpoint_tokens"], 0)
        self.assertEqual(pruned["tail_tokens_est"], 0)
        self.assertEqual(pruned["tail_anchor_ids"], [])
        self.assertEqual(pruned["compaction_count"], 1)
        self.assertEqual(pruned["pivot_turn_idx"], 4)
        self.assertEqual(pruned["pivot_msg_id"], "m1")
        self.assertEqual(pruned["head_last_msg_id"], "h1")
        self.assertEqual(pruned["created_at"], 100)

        # Idem lors de l'élagage par dead_msg_ids (head_last_msg_id ou pivot_msg_id mort)
        pruned_dead = prune_checkpoint_payload(payload, dead_msg_ids={"h2"})
        self.assertIsNotNone(pruned_dead)
        assert pruned_dead is not None
        self.assertEqual(len(pruned_dead["checkpoints"]), 1)
        self.assertEqual(pruned_dead["summary_md"], "")
        self.assertEqual(pruned_dead["summary_xml"], "")
        self.assertEqual(pruned_dead["pivot_msg_id"], "m1")

        # Si le dernier checkpoint survit, summary_md / summary_xml racine sont préservés
        preserved = prune_checkpoint_payload(payload, cutoff_ts=250, live_msg_ids={"m1", "m2"})
        self.assertIsNotNone(preserved)
        assert preserved is not None
        self.assertEqual(preserved["summary_md"], "Résumé contaminé par m2")
        self.assertEqual(preserved["summary_xml"], "<artifact>Résumé contaminé par m2</artifact>")

        # Si aucune entrée ne survit -> None
        self.assertIsNone(
            prune_checkpoint_payload(payload, cutoff_ts=200, live_msg_ids={"m_other"})
        )

    def test_purge_dead_set_dry_run_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "session.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE message_shadows (message_id TEXT PRIMARY KEY);
                    CREATE TABLE rag_index_state (message_id TEXT PRIMARY KEY);
                    CREATE TABLE tool_calls (call_id TEXT PRIMARY KEY, message_id TEXT);
                    CREATE TABLE echo_settings (key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER);
                    """
                )
                ckpt_v2 = {
                    "version": 2,
                    "compaction_count": 2,
                    "pivot_msg_id": "dead_m2",
                    "head_last_msg_id": "dead_h2",
                    "summary_md": "Résumé ckpt 2",
                    "summary_xml": "<artifact>ckpt 2</artifact>",
                    "created_at": 200,
                    "checkpoints": [
                        {
                            "checkpoint_id": "ckpt_1_100",
                            "compaction_count": 1,
                            "pivot_msg_id": "live_m1",
                            "head_last_msg_id": "live_h1",
                            "created_at": 100,
                        },
                        {
                            "checkpoint_id": "ckpt_2_200",
                            "compaction_count": 2,
                            "pivot_msg_id": "dead_m2",
                            "head_last_msg_id": "dead_h2",
                            "created_at": 200,
                        },
                    ],
                }
                orig_json = json.dumps(ckpt_v2)
                conn.execute(
                    "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    ("context_checkpoint", orig_json, 200),
                )
                conn.execute("INSERT INTO message_shadows (message_id) VALUES ('dead_m2')")
                conn.commit()

                dead = DeadSet(
                    message_ids={"dead_m2"},
                    call_ids=set(),
                    cumuls=set(),
                    rag_seeds=set(),
                )

                # 1. dry_run=True préserve intacte la DB
                purge_dead_set(conn, dead, dry_run=True)
                row_dry = conn.execute(
                    "SELECT value FROM echo_settings WHERE key = 'context_checkpoint'"
                ).fetchone()
                self.assertEqual(row_dry[0], orig_json)

                # 2. dry_run=False élague dead_m2, conserve live_m1 et purge summary_md/summary_xml racine
                purge_dead_set(conn, dead, dry_run=False)
                row_pruned = conn.execute(
                    "SELECT value FROM echo_settings WHERE key = 'context_checkpoint'"
                ).fetchone()
                self.assertIsNotNone(row_pruned)
                parsed = json.loads(row_pruned[0])
                self.assertEqual(len(parsed["checkpoints"]), 1)
                self.assertEqual(parsed["checkpoints"][0]["pivot_msg_id"], "live_m1")
                self.assertEqual(parsed["summary_md"], "")
                self.assertEqual(parsed["summary_xml"], "")
                self.assertEqual(parsed["pivot_msg_id"], "live_m1")

                # 3. purge du dernier checkpoint restant -> suppression de la clé
                purge_dead_set(
                    conn,
                    DeadSet(
                        message_ids={"live_m1"},
                        call_ids=set(),
                        cumuls=set(),
                        rag_seeds=set(),
                    ),
                    dry_run=False,
                )
                row_gone = conn.execute(
                    "SELECT value FROM echo_settings WHERE key = 'context_checkpoint'"
                ).fetchone()
                self.assertIsNone(row_gone)
            finally:
                conn.close()

    def test_get_session_checkpoints_no_phantom_db(self) -> None:
        from echo_core import EchoCompactionEngine

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_db = os.path.join(tmpdir, "u1", "c1", "session.db")
            with mock.patch("echo_paths.get_echo_db_path", return_value=fake_db):
                res = EchoCompactionEngine.get_session_checkpoints("u1", "c1")
            self.assertEqual(res, [])
            self.assertEqual(os.listdir(tmpdir), [])


if __name__ == "__main__":
    unittest.main()
