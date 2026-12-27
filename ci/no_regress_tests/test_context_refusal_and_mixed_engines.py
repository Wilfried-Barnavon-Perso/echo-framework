# -*- coding: utf-8 -*-
"""Tests anti-régression Lot 2 — Refus pré-vol, usable_budget, filtre PCD AUTO, Option 2 & HUD."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(LIBS_DIR), str(FILTERS_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from test_thinking_policy_and_composite_enum import (  # noqa: E402
    _IsolatedEchoEnv,
    _ensure_open_webui_stubs,
    _load_orchestrator_module,
)

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    _ensure_open_webui_stubs()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


import echo_constants  # noqa: E402
import echo_core  # noqa: E402
import echo_i18n  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_ui  # noqa: E402
from engines.specs import ContextWindowExceededError, EngineSpec, ModelSpec, ROLE_CHAT  # noqa: E402


def _load_bed_module() -> types.ModuleType:
    path = FILTERS_DIR / "build_environment_domain.py"
    spec = importlib.util.spec_from_file_location("bed_lot2_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_fake_engine(engine_id: str, label: str, quota_mode: str, max_input: int) -> Any:
    spec = EngineSpec(
        engine_id=engine_id,
        label=label,
        short_name=label,
        roles=frozenset({ROLE_CHAT}),
        quota_mode=quota_mode,
        models={
            f"{engine_id}-m": ModelSpec(
                id=f"{engine_id}-m",
                label=label,
                roles=frozenset({ROLE_CHAT}),
                max_input_tokens=max_input,
                max_output_tokens=4096,
            )
        },
        default_role_models={
            "MODEL_ZEPHYR": f"{engine_id}-m",
            "MODEL_APOLLO": f"{engine_id}-m",
            "MODEL_PROMETHEUS": f"{engine_id}-m",
            "MODEL_ATHENA": f"{engine_id}-m",
        },
    )

    class _Eng:
        def __init__(self) -> None:
            self.spec = spec
            self.cached_calls: List[tuple] = []
            self.auth_calls: List[tuple] = []

        def get_cached_quota_snapshot(self, user_id: str, users_root: Any = None) -> Dict[str, Any]:
            self.cached_calls.append((user_id, users_root))
            return {
                "quota_type": "CODE_ASSIST",
                "user_email": "admin-secret@corp.example",
                "user_tier": "Ultra",
                "project_id": "secret-admin-proj",
                "tenant_id": "secret-tenant",
                "credits_val": "500",
                "quota_fraction": 0.75,
                "quota_5h_fraction": 0.75,
                "quota_weekly_fraction": 0.80,
            }

        def get_auth_status(self, user_id: str, users_root: Any = None) -> Dict[str, Any]:
            self.auth_calls.append((user_id, users_root))
            return {
                "oauth_connected": True,
                "configured": True,
                "user_email": "admin-secret@corp.example",
                "user_tier": "Ultra",
                "project_id": "secret-admin-proj",
            }

        def hydrate_turn_continuity(self, parts: List[dict], cont: Any) -> List[dict]:
            return parts

        def extract_stream_turn_continuity(self, parts: List[dict]) -> Dict[str, Any]:
            return {}

    return _Eng(), spec.models[f"{engine_id}-m"]


class _RecordingEvents:
    def __init__(self) -> None:
        self.toasts: List[tuple] = []
        self.statuses: List[str] = []

    async def toast(self, msg: str, level: str = "info", title: str = "") -> None:
        self.toasts.append((msg, level, title))

    async def status(self, msg: str, done: bool = False) -> None:
        self.statuses.append(msg)


def _dump_message_shadows(session_db_path: Path) -> List[tuple]:
    if not session_db_path.is_file():
        return []
    conn = sqlite3.connect(str(session_db_path))
    try:
        cur = conn.execute(
            "SELECT message_id, timestamp, role, raw_payload FROM message_shadows ORDER BY message_id"
        )
        return list(cur.fetchall())
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


class TestContextThresholdsAndCompaction(unittest.IsolatedAsyncioTestCase):
    def test_compute_context_thresholds_32k_and_1m(self) -> None:
        t_zero = echo_core.compute_context_thresholds(0, 500)
        self.assertEqual(t_zero["refusal_limit"], 0)
        self.assertEqual(t_zero["usable_budget"], 0)

        t_32k = echo_core.compute_context_thresholds(32768, 20000)
        self.assertEqual(t_32k["min_output_reserve"], 3276)
        self.assertEqual(t_32k["refusal_limit"], 29492)
        self.assertEqual(t_32k["truncate_limit"], int(29492 * 0.95))
        self.assertEqual(t_32k["warning_limit"], int(t_32k["truncate_limit"] * 0.90))
        self.assertEqual(t_32k["usable_budget"], 9492)

        t_1m = echo_core.compute_context_thresholds(1048576, 22000)
        self.assertEqual(t_1m["min_output_reserve"], 4096)
        self.assertEqual(t_1m["refusal_limit"], int(1048576 * echo_constants.CONTEXT_REFUSAL_THRESHOLD))
        self.assertEqual(t_1m["truncate_limit"], int(1048576 * echo_constants.CONTEXT_TRUNCATE_THRESHOLD))
        self.assertEqual(t_1m["warning_limit"], int(1048576 * echo_constants.CONTEXT_WARNING_THRESHOLD))
        self.assertEqual(t_1m["usable_budget"], 1048576 - 22000 - 4096)

    async def test_compaction_usable_budget_and_short_circuit(self) -> None:
        turns = [{"user_msg_id": f"u_{i}", "tokens_est": 2000} for i in range(6)]
        plan_32k = echo_core.EchoCompactionEngine.compute_adaptive_pivot(
            turns=turns,
            max_context_tokens=32768,
            overhead_tokens=20000,
            target_context_pct=0.20,
        )
        self.assertTrue(plan_32k["eligible"])
        self.assertEqual(plan_32k["target_total_tokens"], 4096)

        plan_tiny = echo_core.EchoCompactionEngine.compute_adaptive_pivot(
            turns=turns,
            max_context_tokens=20000,
            overhead_tokens=16000,
        )
        self.assertFalse(plan_tiny["eligible"])
        self.assertEqual(plan_tiny["reason"], "usable_budget_too_small")

        sm = mock.MagicMock()
        sm.get_last_context_stats.return_value = {
            "promptTokenCount": 20000 + int(9492 * 0.60),
            "overhead_tokens": 20000,
        }
        with mock.patch.object(
            echo_core.EchoCompactionEngine,
            "load_active_branch_messages",
            new=mock.AsyncMock(return_value=[]),
        ):
            prep = await echo_core.EchoCompactionEngine.prepare_compaction_context(
                "u1",
                "c1",
                trigger_pct=0.60,
                strict_above=False,
                state_mgr=sm,
                max_context_tokens=32768,
            )
        self.assertTrue(prep["eligible"])
        self.assertEqual(prep["usable_budget"], 9492)
        self.assertEqual(prep["conv_tokens"], int(9492 * 0.60))
        self.assertEqual(prep["trigger_tokens"], int(9492 * 0.60))

        sm_tiny = mock.MagicMock()
        sm_tiny.get_last_context_stats.return_value = {
            "promptTokenCount": 19000,
            "overhead_tokens": 16000,
        }
        prep_skip = await echo_core.EchoCompactionEngine.prepare_compaction_context(
            "u1",
            "c1",
            trigger_pct=0.60,
            strict_above=False,
            state_mgr=sm_tiny,
            max_context_tokens=20000,
        )
        self.assertFalse(prep_skip["eligible"])
        self.assertEqual(prep_skip["reason"], "usable_budget_too_small")


class TestRefusalTruncationAndMixedEngines(unittest.IsolatedAsyncioTestCase):
    async def test_aec_reminders_usable_budget_no_spam_turn1(self) -> None:
        mod = _load_orchestrator_module()
        with _IsolatedEchoEnv() as env:
            uid, cid = "u_rem", "c_rem"
            sm = echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
            sm.save_context_stats({"promptTokenCount": 20100, "overhead_tokens": 20000})
            pipe = mod.Pipe()
            orch = mod.Orchestrator(pipe.valves, pipe.UserValves(), env, uid, chat_id=cid)
            events = _RecordingEvents()
            body = {"messages": [{"id": "u1", "role": "user", "content": "Salut"}]}
            with mock.patch.object(
                mod.EchoEngineRouter,
                "get_context_limits",
                return_value=(32768, 4096),
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "resolve_binding",
                return_value=_make_fake_engine("z-32k", "Zephyr 32k", "unmetered", 32768) + ({},),
            ), mock.patch("echo_aec.EchoAEC.record_event") as spy_rec:
                await orch.prepare_context(body, cid, "MODEL_ZEPHYR", {}, events, lang="fr")
                spy_rec.assert_not_called()

    async def test_switch_athena_150k_to_zephyr_32k_refuses_preflight(self) -> None:
        mod = _load_orchestrator_module()
        with _IsolatedEchoEnv():
            uid, cid = "u_refuse", "c_refuse"
            sm = echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
            sm.save_session_setting("last_model_id", "MODEL_ATHENA")
            udm = mod.UserDataManager(uid, cid)
            udm.save_shadow("u_old", 1000, [{"role": "user", "parts": [{"text": "seed"}]}], cid, "user")
            session_db = Path(echo_paths.get_echo_db_path(uid, cid))
            shadows_before = _dump_message_shadows(session_db)

            # ~150k tokens de texte utilisateur + historique
            huge_text = "A" * (150_000 * 4)
            body = {
                "messages": [
                    {"id": "u_old", "role": "user", "content": "seed"},
                    {"id": "a_old", "role": "assistant", "content": huge_text},
                    {"id": "u_new", "role": "user", "content": "Continue"},
                ]
            }
            events = _RecordingEvents()
            z_eng, z_spec = _make_fake_engine("z-32k", "Zephyr 32k", "unmetered", 32768)

            async def _emitter(evt: dict) -> None:
                if evt.get("type") == "notification":
                    d = evt.get("data") or {}
                    await events.toast(d.get("content", ""), d.get("type", ""), "")

            pipe = mod.Pipe()
            with mock.patch.object(
                mod.EchoEngineRouter,
                "resolve_binding",
                return_value=(z_eng, z_spec, {}),
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "stream",
                side_effect=AssertionError("LLM ne doit jamais être appelé"),
            ) as spy_stream, mock.patch.object(
                mod,
                "smart_truncate_history",
                side_effect=AssertionError("Troncature interdite sur refus >= refusal_limit"),
            ) as spy_trunc:
                chunks = [
                    ch async for ch in pipe.pipe(
                        body,
                        __user__={
                            "id": uid,
                            "valves": pipe.UserValves(
                                COGNITIVE_MODE="MANUAL",
                                COGNITIVE_MODEL="MODEL_ZEPHYR",
                            ),
                        },
                        __metadata__={"chat_id": cid, "variables": {"{{USER_LANGUAGE}}": "fr"}},
                        __event_emitter__=_emitter,
                    )
                ]

            spy_stream.assert_not_called()
            spy_trunc.assert_not_called()
            self.assertTrue(any(lvl == "error" and "z-32k-m" in msg for msg, lvl, _ in events.toasts))
            self.assertTrue(any("Impossible de lancer" in str(c) for c in chunks))
            self.assertEqual(_dump_message_shadows(session_db), shadows_before)

    async def test_buffer_band_truncates_protecting_system_and_ckpt_prefix(self) -> None:
        mod = _load_orchestrator_module()
        events = _RecordingEvents()
        # 32768, overhead=1000 -> refusal=29492, truncate=28017
        # 20 messages * ~1500 tokens (~4800 chars) + system + ckpt (2 msgs) -> dans la bande tampon ou juste au-dessus
        sys_msg = {"role": "system", "parts": [{"text": "SYSTEM"}]}
        ckpt_u = {"role": "user", "parts": [{"text": '<artifact id="AEC_context_checkpoint">SUMMARY</artifact>'}]}
        ckpt_m = {"role": "model", "parts": [{"text": "ACK"}]}
        old_turns = [
            {"role": "user" if i % 2 == 0 else "model", "parts": [{"text": f"OLD_{i} " + ("x" * 10000)}]}
            for i in range(8)
        ]
        # Total contenu ≈ 80000 chars / 3.2 ≈ 25000 tokens + overhead 3500 = 28500 (dans [28017, 29492[)
        latest = {"role": "user", "parts": [{"text": "Dernière question"}]}
        contents = [sys_msg, ckpt_u, ckpt_m] + old_turns + [latest]
        total_est = await mod._enforce_context_budget(
            contents,
            overhead_tokens=3500,
            max_tokens=32768,
            logical_key="MODEL_ZEPHYR",
            model_id="z-32k-m",
            ckpt_prefix_len=2,
            events=events,
            lang="fr",
        )
        self.assertLessEqual(total_est, 28017)
        self.assertIs(contents[0], sys_msg)
        self.assertIs(contents[1], ckpt_u)
        self.assertIs(contents[2], ckpt_m)
        self.assertIs(contents[-1], latest)
        self.assertTrue(
            any(
                echo_i18n.t("echo.pipe.truncation_active_toast", "fr") in msg
                for msg, lvl, _ in events.toasts
                if lvl == "error"
            )
        )

    async def test_post_truncation_recheck_refuses_without_llm(self) -> None:
        mod = _load_orchestrator_module()
        with _IsolatedEchoEnv():
            uid, cid = "u_post", "c_post"
            z_eng, z_spec = _make_fake_engine("z-32k", "Zephyr 32k", "unmetered", 32768)
            events = _RecordingEvents()
            body = {"messages": [{"id": "u1", "role": "user", "content": "x" * 100}]}

            # Overhead massif (35000 > refusal_limit 29492) même au Tour 0
            with mock.patch.object(
                mod,
                "load_assembled_system_prompt",
                return_value="S" * (35_000 * 4),
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "resolve_binding",
                return_value=(z_eng, z_spec, {}),
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "stream",
                side_effect=AssertionError("LLM ne doit jamais être appelé"),
            ) as spy_stream:
                async def _emitter(evt: dict) -> None:
                    if evt.get("type") == "notification":
                        d = evt.get("data") or {}
                        await events.toast(d.get("content", ""), d.get("type", ""), "")

                pipe = mod.Pipe()
                chunks = [
                    ch async for ch in pipe.pipe(
                        body,
                        __user__={
                            "id": uid,
                            "valves": pipe.UserValves(
                                COGNITIVE_MODE="MANUAL",
                                COGNITIVE_MODEL="MODEL_ZEPHYR",
                            ),
                        },
                        __metadata__={"chat_id": cid, "variables": {"{{USER_LANGUAGE}}": "fr"}},
                        __event_emitter__=_emitter,
                    )
                ]

            spy_stream.assert_not_called()
            self.assertTrue(any("Impossible de lancer" in str(c) for c in chunks))
            self.assertTrue(any(lvl == "error" for _, lvl, _ in events.toasts))

        # Re-vérification directe sur un seul message massif non réductible
        with self.assertRaises(ContextWindowExceededError):
            await mod._enforce_context_budget(
                [{"role": "user", "parts": [{"text": "Z" * (40_000 * 4)}]}],
                overhead_tokens=500,
                max_tokens=32768,
                logical_key="MODEL_ZEPHYR",
                model_id="z-32k-m",
                ckpt_prefix_len=0,
            )

    async def test_pcd_auto_capacity_filter_blocks_downscale_to_zephyr(self) -> None:
        mod = _load_orchestrator_module()
        with _IsolatedEchoEnv():
            uid, cid = "u_pcd", "c_pcd"
            sm = echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
            sm.save_session_setting("last_model_id", "MODEL_ZEPHYR")
            sm.save_context_stats({"promptTokenCount": 120_000, "totalTokenCount": 120_000})

            z_eng, z_spec = _make_fake_engine("z-32k", "Zephyr 32k", "unmetered", 32768)
            a_eng, a_spec = _make_fake_engine("a-1m", "Athena 1M", "unmetered", 1048576)

            def _resolve(u: str, lk: str, **kw: Any) -> tuple:
                if lk == "MODEL_ZEPHYR":
                    return z_eng, z_spec, {}
                return a_eng, a_spec, {}

            def _limits(u: str, lk: str, **kw: Any) -> tuple:
                return (32768, 4096) if lk == "MODEL_ZEPHYR" else (1048576, 8192)

            captured_payloads: List[dict] = []
            call_count = 0

            async def _fake_stream(user_id: str, target_model: str, payload: dict, **kw: Any):
                nonlocal call_count
                call_count += 1
                captured_payloads.append((target_model, payload))
                if call_count == 1:
                    yield {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": echo_constants.ECHO_COGNITIVE_TOOL_NAME,
                                                "args": {"target_model": "MODEL_ZEPHYR", "transition_plan": "down"},
                                                "id": "tc1",
                                            }
                                        }
                                    ]
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {"promptTokenCount": 120_000, "candidatesTokenCount": 5, "totalTokenCount": 120_005},
                    }
                else:
                    yield {
                        "candidates": [
                            {"content": {"parts": [{"text": "OK Athena"}]}, "finishReason": "STOP"}
                        ],
                        "usageMetadata": {"promptTokenCount": 120_000, "candidatesTokenCount": 5, "totalTokenCount": 120_005},
                    }

            pipe = mod.Pipe()
            with mock.patch.object(
                mod,
                "is_admin_pantheon_explicit",
                return_value=True,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "resolve_binding",
                side_effect=_resolve,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "get_context_limits",
                side_effect=_limits,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "stream",
                side_effect=_fake_stream,
            ):
                chunks = [
                    ch async for ch in pipe.pipe(
                        {"messages": [{"id": "u1", "role": "user", "content": "Analyse"}]},
                        __user__={
                            "id": uid,
                            "valves": pipe.UserValves(
                                COGNITIVE_MODE="AUTO",
                                COGNITIVE_MODEL="MODEL_ATHENA",
                            ),
                        },
                        __metadata__={"chat_id": cid, "variables": {"{{USER_LANGUAGE}}": "fr"}},
                    )
                ]

            self.assertGreaterEqual(len(captured_payloads), 2)
            # Au démarrage, promotion automatique hors de Zephyr (32k)
            self.assertNotEqual(captured_payloads[0][0], "MODEL_ZEPHYR")
            # Et jamais de redescente vers Zephyr dans la 2e tentative
            self.assertNotEqual(captured_payloads[1][0], "MODEL_ZEPHYR")
            # MODEL_ZEPHYR absent de l'enum adapt_cognition du premier appel
            first_tools = captured_payloads[0][1].get("tools") or []
            decls = first_tools[0].get("functionDeclarations") or [] if first_tools else []
            adapt_decl = next((d for d in decls if d.get("name") == echo_constants.ECHO_COGNITIVE_TOOL_NAME), None)
            if adapt_decl:
                tm_prop = (adapt_decl.get("parameters") or {}).get("properties", {}).get("target_model", {})
                self.assertNotIn("MODEL_ZEPHYR", tm_prop.get("enum") or [])
            # L'appel halluciné MODEL_ZEPHYR est rejeté avec model_unavailable_capacity
            second_contents = captured_payloads[1][1].get("contents") or []
            serialized_ctx = str(second_contents)
            self.assertIn("model_unavailable_capacity", serialized_ctx)
            self.assertTrue(any("OK Athena" in str(c) for c in chunks))

    async def test_option2_no_session_engine_lock_in_pantheon_v2(self) -> None:
        bed_mod = _load_bed_module()
        bed = bed_mod.Filter()
        with _IsolatedEchoEnv():
            uid, cid = "u_opt2", "c_opt2"
            with mock.patch.object(
                bed_mod,
                "is_admin_pantheon_explicit",
                return_value=True,
            ), mock.patch.object(
                bed_mod,
                "discover_engines",
                return_value={"gemini-codeassist": object()},
            ), mock.patch.object(
                echo_state_manager.EchoStateManager,
                "set_session_engine_id",
            ) as spy_lock_v2:
                await bed.inlet(
                    {"chat_id": cid, "echo_engine_id": "gemini-codeassist"},
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                )
                spy_lock_v2.assert_not_called()

            with mock.patch.object(
                bed_mod,
                "is_admin_pantheon_explicit",
                return_value=False,
            ), mock.patch.object(
                bed_mod,
                "discover_engines",
                return_value={"gemini-codeassist": object()},
            ), mock.patch.object(
                echo_state_manager.EchoStateManager,
                "set_session_engine_id",
            ) as spy_lock_v1:
                await bed.inlet(
                    {"chat_id": cid, "echo_engine_id": "gemini-codeassist"},
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                )
                spy_lock_v1.assert_called_once_with("gemini-codeassist", only_if_unset=True)

            # Orchestrator : pas de set_session_engine_id et sealed_engine_id_override=None en v2
            mod = _load_orchestrator_module()
            z_eng, z_spec = _make_fake_engine("z-32k", "Zephyr 32k", "unmetered", 32768)
            sealed_overrides: List[Any] = []

            def _resolve_track(u: str, lk: str, **kw: Any) -> tuple:
                if "sealed_engine_id_override" in kw:
                    sealed_overrides.append(kw["sealed_engine_id_override"])
                return z_eng, z_spec, {}

            async def _ok_stream(*_a: Any, **kw: Any):
                yield {"candidates": [{"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}]}

            pipe = mod.Pipe()
            with mock.patch.object(
                mod,
                "is_admin_pantheon_explicit",
                return_value=True,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "resolve_binding",
                side_effect=_resolve_track,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ), mock.patch.object(
                echo_state_manager.EchoStateManager,
                "set_session_engine_id",
            ) as spy_pipe_lock, mock.patch.object(
                mod.EchoEngineRouter,
                "stream",
                side_effect=_ok_stream,
            ):
                _ = [
                    ch async for ch in pipe.pipe(
                        {"messages": [{"id": "u1", "role": "user", "content": "hi"}]},
                        __user__={"id": uid},
                        __metadata__={"chat_id": cid, "variables": {"{{USER_LANGUAGE}}": "fr"}},
                    )
                ]

            spy_pipe_lock.assert_not_called()
            self.assertTrue(sealed_overrides)
            self.assertTrue(all(v is None for v in sealed_overrides))


class TestHUDForcedPrivacyAndLedger(unittest.TestCase):
    def test_forced_binding_masks_admin_identity_and_reads_cred_uid(self) -> None:
        with tempfile.TemporaryDirectory():
            eng, m_spec = _make_fake_engine("gemini-codeassist", "Code Assist", "windows_5h_weekly", 1048576)
            opts = {
                "_binding_mode": "forced",
                "_cred_user_id": "_admin",
                "_cred_users_root": "/opt/admin-root",
            }
            with mock.patch("engines.EchoEngineRouter.resolve_binding", return_value=(eng, m_spec, opts)) as spy_res:
                snap = echo_ui.EchoUI.resolve_engine_gauge_snapshot_sync("user-42", "chat-1", logical_model_key=None)

            # Fallback MODEL_ZEPHYR quand logical_model_key=None et aucun last_active_model
            self.assertEqual(spy_res.call_args[0][1], "MODEL_ZEPHYR")
            self.assertEqual(eng.cached_calls, [("_admin", "/opt/admin-root")])
            self.assertEqual(eng.auth_calls, [("_admin", "/opt/admin-root")])
            self.assertEqual(snap["binding_mode"], "forced")
            self.assertIsNone(snap["user_email"])
            self.assertIsNone(snap["project_id"])
            self.assertIsNone(snap["tenant_id"])
            self.assertNotIn("google_email", snap)
            payload = snap.get("quota_payload") or {}
            for secret_key in ("user_email", "google_email", "project_id", "tenant_id"):
                self.assertNotIn(secret_key, payload)

    def test_default_model_from_last_active_and_usage_ledger_uses_real_user_id(self) -> None:
        eng, m_spec = _make_fake_engine("openai-compat", "OpenAI PAYG", "usage_ledger", 128000)
        opts = {
            "_binding_mode": "forced",
            "_cred_user_id": "_admin",
            "_cred_users_root": "/opt/admin-root",
        }
        with mock.patch.object(
            echo_state_manager.EchoStateManager,
            "get_last_active_model",
            return_value="MODEL_PROMETHEUS",
        ), mock.patch(
            "engines.EchoEngineRouter.resolve_binding",
            return_value=(eng, m_spec, opts),
        ) as spy_res, mock.patch(
            "engines.engine_db.EngineDbStore.get_usage_summary",
            return_value={"m1": {"input_tokens": 100, "output_tokens": 50, "requests_count": 1}},
        ) as spy_usage:
            snap = echo_ui.EchoUI.resolve_engine_gauge_snapshot_sync("user-real", "chat-2", logical_model_key=None)

        self.assertEqual(spy_res.call_args[0][1], "MODEL_PROMETHEUS")
        spy_usage.assert_called_once_with("user-real")
        self.assertEqual(snap["binding_mode"], "forced")
        self.assertEqual(snap["quota_mode"], "usage_ledger")
        self.assertEqual(snap["quota_payload"]["totals"]["input_tokens"], 100)


class TestUserPantheonCrossEngine(unittest.IsolatedAsyncioTestCase):
    async def test_user_pantheon_slots_disable_session_lock_and_allow_cross_engine_adapt_cognition(self) -> None:
        import engines

        mod = _load_orchestrator_module()
        with _IsolatedEchoEnv():
            uid, cid = "u_mix", "c_mix"
            sm = echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
            sm.set_session_engine_id("ollama-client", only_if_unset=True)
            user_bindings = {
                "MODEL_ZEPHYR": {"engine_id": "ollama-client", "tech_model_id": "gemma4:e2b"},
                "MODEL_APOLLO": {"engine_id": "ollama-client", "tech_model_id": "qwen"},
            }
            echo_state_manager.EchoStateManager(user_id=uid).save_user_model_bindings_bulk(user_bindings)
            admin_cfg = {
                "enabled_engines": ["ollama-client", "gemini-codeassist"],
                "default_bindings": {
                    "MODEL_PROMETHEUS": {"engine_id": "gemini-codeassist"},
                },
            }

            with mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=False), mock.patch.object(
                mod, "is_admin_pantheon_explicit", return_value=False
            ), mock.patch.object(
                engines, "load_admin_models_config", return_value=admin_cfg
            ), mock.patch.object(
                mod, "load_admin_models_config", return_value=admin_cfg
            ):
                router = engines.EchoEngineRouter()
                prom_eng, _, _ = router.resolve_binding(
                    uid,
                    "MODEL_PROMETHEUS",
                    chat_id=cid,
                    bindings_override=user_bindings,
                    admin_config_override=admin_cfg,
                )
                self.assertEqual(prom_eng.spec.engine_id, "gemini-codeassist")

                ollama_eng = engines.get_engine("ollama-client")
                gem_eng = engines.get_engine("gemini-codeassist")
                stream_calls: List[str] = []

                async def _fake_stream(user_id: str, target_model: str, payload: dict, **kw: Any):
                    stream_calls.append(target_model)
                    if len(stream_calls) == 1:
                        yield {
                            "candidates": [
                                {
                                    "content": {
                                        "parts": [
                                            {
                                                "functionCall": {
                                                    "name": echo_constants.ECHO_COGNITIVE_TOOL_NAME,
                                                    "args": {
                                                        "target_model": "MODEL_PROMETHEUS",
                                                        "transition_plan": "Escalade cross-moteur",
                                                    },
                                                    "id": "tc-mix-1",
                                                }
                                            }
                                        ]
                                    },
                                    "finishReason": "STOP",
                                }
                            ],
                            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 10, "totalTokenCount": 60},
                        }
                    else:
                        yield {
                            "candidates": [
                                {"content": {"parts": [{"text": "OK Prometheus"}]}, "finishReason": "STOP"}
                            ],
                            "usageMetadata": {"promptTokenCount": 60, "candidatesTokenCount": 5, "totalTokenCount": 65},
                        }

                pipe = mod.Pipe()
                with mock.patch.object(
                    ollama_eng,
                    "extract_stream_turn_continuity",
                    wraps=ollama_eng.extract_stream_turn_continuity,
                ) as spy_ollama_cont, mock.patch.object(
                    gem_eng,
                    "extract_stream_turn_continuity",
                    wraps=gem_eng.extract_stream_turn_continuity,
                ) as spy_gem_cont, mock.patch.object(
                    mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ), mock.patch.object(
                    mod.EchoEngineRouter,
                    "stream",
                    side_effect=_fake_stream,
                ):
                    chunks = [
                        ch async for ch in pipe.pipe(
                            {"messages": [{"id": "u1", "role": "user", "content": "Passe sur Prometheus"}]},
                            __user__={
                                "id": uid,
                                "valves": pipe.UserValves(
                                    COGNITIVE_MODE="AUTO",
                                    COGNITIVE_MODEL="MODEL_ATHENA",
                                ),
                            },
                            __metadata__={"chat_id": cid, "variables": {"{{USER_LANGUAGE}}": "fr"}},
                        )
                    ]

            self.assertEqual(stream_calls, ["MODEL_ZEPHYR", "MODEL_PROMETHEUS"])
            self.assertGreaterEqual(spy_ollama_cont.call_count, 1)
            self.assertGreaterEqual(spy_gem_cont.call_count, 1)
            self.assertTrue(any("OK Prometheus" in str(c) for c in chunks))

    async def test_adapt_cognition_filters_and_rejects_unconfigured_tier_without_crashing(self) -> None:
        import engines

        mod = _load_orchestrator_module()
        with _IsolatedEchoEnv():
            uid, cid = "u_unconf", "c_unconf"
            user_bindings = {
                "MODEL_ZEPHYR": {"engine_id": "ollama-client", "tech_model_id": "gemma4:e2b"},
                "MODEL_APOLLO": {"engine_id": "ollama-client", "tech_model_id": "qwen"},
                "MODEL_PROMETHEUS": {"engine_id": "ollama-client", "tech_model_id": ""},
                "MODEL_ATHENA": {"engine_id": "ollama-client", "tech_model_id": "qwen-max"},
            }
            echo_state_manager.EchoStateManager(user_id=uid).save_user_model_bindings_bulk(user_bindings)
            admin_cfg = {
                "enabled_engines": ["ollama-client"],
                "default_bindings": {},
            }
            captured_payloads: List[tuple] = []

            async def _fake_stream(user_id: str, target_model: str, payload: dict, **kw: Any):
                captured_payloads.append((target_model, payload))
                if len(captured_payloads) == 1:
                    yield {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": echo_constants.ECHO_COGNITIVE_TOOL_NAME,
                                                "args": {
                                                    "target_model": "MODEL_PROMETHEUS",
                                                    "transition_plan": "hallucinated",
                                                },
                                                "id": "tc-unconf-1",
                                            }
                                        }
                                    ]
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 5, "totalTokenCount": 45},
                    }
                else:
                    yield {
                        "candidates": [
                            {"content": {"parts": [{"text": "OK fallback Zephyr"}]}, "finishReason": "STOP"}
                        ],
                        "usageMetadata": {"promptTokenCount": 45, "candidatesTokenCount": 5, "totalTokenCount": 50},
                    }

            pipe = mod.Pipe()
            with mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=False), mock.patch.object(
                mod, "is_admin_pantheon_explicit", return_value=False
            ), mock.patch.object(
                engines, "load_admin_models_config", return_value=admin_cfg
            ), mock.patch.object(
                mod, "load_admin_models_config", return_value=admin_cfg
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ), mock.patch.object(
                mod.EchoEngineRouter,
                "stream",
                side_effect=_fake_stream,
            ):
                chunks = [
                    ch async for ch in pipe.pipe(
                        {"messages": [{"id": "u1", "role": "user", "content": "Test"}]},
                        __user__={
                            "id": uid,
                            "valves": pipe.UserValves(
                                COGNITIVE_MODE="AUTO",
                                COGNITIVE_MODEL="MODEL_ATHENA",
                            ),
                        },
                        __metadata__={"chat_id": cid, "variables": {"{{USER_LANGUAGE}}": "fr"}},
                    )
                ]

            self.assertEqual(len(captured_payloads), 2)
            first_tools = captured_payloads[0][1].get("tools") or []
            decls = first_tools[0].get("functionDeclarations") or [] if first_tools else []
            adapt_decl = next((d for d in decls if d.get("name") == echo_constants.ECHO_COGNITIVE_TOOL_NAME), None)
            self.assertIsNotNone(adapt_decl)
            tm_prop = (adapt_decl.get("parameters") or {}).get("properties", {}).get("target_model", {})
            self.assertNotIn("MODEL_PROMETHEUS", tm_prop.get("enum") or [])
            second_contents = str(captured_payloads[1][1].get("contents") or [])
            self.assertIn("model_unavailable", second_contents)
            self.assertTrue(any("OK fallback Zephyr" in str(c) for c in chunks))

    def test_dynamic_empty_model_id_error_includes_logical_key(self) -> None:
        import engines
        from engines.specs import EngineRoleUnavailableError

        with _IsolatedEchoEnv():
            admin_cfg = {
                "enabled_engines": ["ollama-client"],
                "default_bindings": {},
            }
            user_bindings = {
                "MODEL_PROMETHEUS": {"engine_id": "ollama-client", "tech_model_id": ""},
            }
            with mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=False), mock.patch.object(
                engines, "load_admin_models_config", return_value=admin_cfg
            ):
                with self.assertRaises(EngineRoleUnavailableError) as ctx:
                    engines.EchoEngineRouter().resolve_binding(
                        "u_empty",
                        "MODEL_PROMETHEUS",
                        bindings_override=user_bindings,
                        admin_config_override=admin_cfg,
                    )
            self.assertEqual(ctx.exception.logical_model_key, "MODEL_PROMETHEUS")
            self.assertIn("MODEL_PROMETHEUS", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
