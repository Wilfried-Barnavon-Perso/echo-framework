# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression du support déclaratif multi-instances de moteurs IA (Lot 1)."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _test_isolation  # noqa: F401
from _test_isolation import ModuleIsolationGuard, REPO_ROOT
from _test_stubs import load_module_from_path as _shared_load_module_from_path

LIBS_DIR = str(REPO_ROOT / "14-owui-libs")
if LIBS_DIR not in sys.path:
    sys.path.insert(0, LIBS_DIR)

import engines  # noqa: E402
import engines.admin_config  # noqa: E402
import engines.helpers  # noqa: E402
import echo_eval_bridge  # noqa: E402
import echo_evals  # noqa: E402
import echo_pricing  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import (  # noqa: E402
    EchoEngineRouter,
    EngineRoleUnavailableError,
    allocate_next_instance_id,
    apply_admin_overrides_to_engine_dict,
    discover_engines,
    format_logical_model_label,
    format_model_status_display,
    get_engine,
    get_engine_spec,
    invalidate_admin_models_config_cache,
    is_engine_enabled,
    list_engine_specs,
    parse_instance_id,
    register_engine,
    sanitize_instance_display_name,
)
from engines.engine_db import get_user_engine_db_path  # noqa: E402
from engines.specs import EngineSpec, ModelSpec, ROLE_CHAT, ServiceTierSpec, ThinkingSpec  # noqa: E402

_BASE_ENGINES = {
    "gemini-codeassist",
    "gemini-aistudio",
    "gemini-vertex",
    "microsoft-edgetts",
    "ollama-client",
    "openai-compat",
}
_ISO_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISO_GUARD.snapshot()


def tearDownModule() -> None:
    invalidate_admin_models_config_cache()
    _ISO_GUARD.restore()


def _load_module_from_path(name: str, rel_path: str):
    return _shared_load_module_from_path(name, REPO_ROOT / rel_path)


class TestDiscoveryAndSchema(unittest.TestCase):
    """Bloc 1 : Découverte canonique & max_instances."""

    def test_canonical_discovery_and_max_instances(self) -> None:
        discovered = discover_engines(force=True)
        self.assertEqual(set(discovered.keys()), _BASE_ENGINES)
        self.assertEqual({s.engine_id for s in list_engine_specs()}, _BASE_ENGINES)
        self.assertEqual(discovered["ollama-client"].max_instances, 10)
        self.assertEqual(discovered["openai-compat"].max_instances, 10)
        self.assertEqual(discovered["gemini-vertex"].max_instances, 10)
        for single_eid in ("gemini-codeassist", "gemini-aistudio", "microsoft-edgetts"):
            self.assertEqual(discovered[single_eid].max_instances, 1)
        for eid, spec in discovered.items():
            pub = spec.to_public_dict()
            self.assertIn("short_name", pub, eid)
            self.assertEqual(pub["short_name"], spec.short_name)
            self.assertIn("max_instances", pub, eid)
            self.assertEqual(pub["max_instances"], spec.max_instances)


class TestLazyResolutionAndIsolation(unittest.TestCase):
    """Bloc 2 : Résolution paresseuse, rejets & isolation."""

    def test_lazy_resolution_for_all_valid_derived_indices(self) -> None:
        base_specs = discover_engines(force=True)
        for base_id in ("openai-compat", "ollama-client", "gemini-vertex"):
            for idx in range(2, 11):
                eid = f"{base_id}-{idx}"
                self.assertEqual(parse_instance_id(eid, base_specs), (base_id, idx))
                spec = get_engine_spec(eid)
                self.assertEqual(spec.engine_id, eid)
                self.assertEqual(spec.label, f"{base_specs[base_id].label} #{idx}")
                self.assertEqual(spec.short_name, f"{base_specs[base_id].short_name} #{idx}")
                self.assertEqual(spec.max_instances, 1)
                drv = get_engine(eid)
                self.assertEqual(drv.spec.engine_id, eid)

    def test_invalid_instance_ids_rejected(self) -> None:
        base_specs = discover_engines(force=True)
        invalid = (
            "openai-compat-0",
            "openai-compat-1",
            "openai-compat-11",
            "openai-compat-02",
            "gemini-aistudio-2",
            "microsoft-edgetts-2",
            "unknown-2",
        )
        for eid in invalid:
            self.assertIsNone(parse_instance_id(eid, base_specs), eid)
            with self.assertRaises(KeyError, msg=eid):
                get_engine_spec(eid)
            with self.assertRaises(KeyError, msg=eid):
                get_engine(eid)

    def test_derived_instances_do_not_pollute_specs_and_isolate_dbs(self) -> None:
        drv1 = get_engine("openai-compat")
        drv2 = get_engine("openai-compat-2")
        self.assertIsNot(drv1, drv2)
        self.assertNotIn("openai-compat-2", engines._ENGINE_SPECS)
        self.assertNotIn("openai-compat-2", discover_engines())

        with tempfile.TemporaryDirectory() as tmp:
            p1 = get_user_engine_db_path("u1", drv1.spec.engine_id, users_root=tmp)
            p2 = get_user_engine_db_path("u1", drv2.spec.engine_id, users_root=tmp)
            self.assertTrue(p1.endswith("engine-openai-compat.db"))
            self.assertTrue(p2.endswith("engine-openai-compat-2.db"))
            self.assertNotEqual(p1, p2)

    def test_register_engine_invalidates_derived_cache_and_cache_identity(self) -> None:
        self.assertIs(engines._ADMIN_CFG_CACHE, engines.helpers._ADMIN_CFG_CACHE)
        self.assertIs(engines._ADMIN_CFG_CACHE, engines.admin_config._ADMIN_CFG_CACHE)

        orig_spec = get_engine_spec("openai-compat")
        orig_cls = engines._ENGINE_CLASSES["openai-compat"]
        cached_drv2 = get_engine("openai-compat-2")
        self.assertIn("openai-compat-2", engines._ENGINE_INSTANCES)
        try:
            updated_spec = EngineSpec(
                engine_id=orig_spec.engine_id,
                label="OpenAI Compat Updated",
                short_name="Compat OpenAI Upd",
                roles=orig_spec.roles,
                models=orig_spec.models,
                default_role_models=orig_spec.default_role_models,
                auth_schema=orig_spec.auth_schema,
                concurrency=orig_spec.concurrency,
                resilience=orig_spec.resilience,
                service_tiers=orig_spec.service_tiers,
                custom_options=orig_spec.custom_options,
                uses_user_db=orig_spec.uses_user_db,
                uses_session_db=orig_spec.uses_session_db,
                quota_mode=orig_spec.quota_mode,
                continuity_part_keys=orig_spec.continuity_part_keys,
                optional_role_options=orig_spec.optional_role_options,
                model_selection_mode=orig_spec.model_selection_mode,
                max_instances=orig_spec.max_instances,
            )
            register_engine(updated_spec, orig_cls)
            self.assertNotIn("openai-compat-2", engines._ENGINE_INSTANCES)
            new_drv2 = get_engine("openai-compat-2")
            self.assertIsNot(new_drv2, cached_drv2)
            self.assertEqual(new_drv2.spec.label, "OpenAI Compat Updated #2")
            self.assertEqual(new_drv2.spec.short_name, "Compat OpenAI Upd #2")
        finally:
            register_engine(orig_spec, orig_cls)


class TestSanitizationAndAllocation(unittest.TestCase):
    """Bloc 3 : Sanitization display_name & allocation d'index."""

    def test_sanitize_display_name(self) -> None:
        self.assertEqual(sanitize_instance_display_name(""), "")
        self.assertEqual(sanitize_instance_display_name(None), "")
        self.assertEqual(sanitize_instance_display_name("  Groq   Fast  "), "Groq Fast")
        self.assertEqual(sanitize_instance_display_name("a" * 48), "a" * 48)
        for bad in ("a\nb", "a\x00b", "a\x7fb", "abc\u202edef", "abc\u2066def", "a" * 49):
            with self.assertRaises(ValueError, msg=repr(bad)):
                sanitize_instance_display_name(bad)
        with self.assertRaises(ValueError):
            sanitize_instance_display_name("Groq", existing_labels_lower={"groq"})

    def test_allocate_next_instance_id_and_enabled_inheritance(self) -> None:
        base_specs = discover_engines(force=True)
        imap: dict = {}
        eid2, idx2 = allocate_next_instance_id("openai-compat", imap, base_specs)
        self.assertEqual((eid2, idx2), ("openai-compat-2", 2))
        imap[eid2] = {"base_engine_id": "openai-compat", "instance_index": 2, "display_name": "Two"}

        eid3, idx3 = allocate_next_instance_id("openai-compat", imap, base_specs)
        self.assertEqual((eid3, idx3), ("openai-compat-3", 3))
        imap[eid3] = {"base_engine_id": "openai-compat", "instance_index": 3, "display_name": "Three"}

        imap.pop("openai-compat-2")
        self.assertEqual(allocate_next_instance_id("openai-compat", imap, base_specs), ("openai-compat-2", 2))

        full_map = {f"openai-compat-{k}": {} for k in range(2, 11)}
        with self.assertRaisesRegex(ValueError, "max_instances_reached"):
            allocate_next_instance_id("openai-compat", full_map, base_specs)
        with self.assertRaisesRegex(ValueError, "multi_instance_unsupported"):
            allocate_next_instance_id("gemini-aistudio", {}, base_specs)

        self.assertTrue(is_engine_enabled("openai-compat-2", ["openai-compat"], base_specs))
        self.assertFalse(is_engine_enabled("openai-compat-2", ["gemini-aistudio"], base_specs))


class TestStateManagerCrud(unittest.TestCase):
    """Bloc 4 : CRUD atomique EchoStateManager."""

    def test_crud_and_session_engine_fallback(self) -> None:
        vault_key = base64.b64encode(os.urandom(32)).decode("ascii")
        with (
            mock.patch.dict(os.environ, {"ECHO_VAULT_ENCRYPTION_KEY": vault_key}, clear=False),
            tempfile.TemporaryDirectory() as tmp,
        ):
            sm = EchoStateManager(user_id="u_crud", chat_id=None, db_root_dir=tmp)
            self.assertEqual(sm.get_user_engine_instances(), {})
            self.assertFalse(os.path.exists(sm.identity_db_path))

            created = sm.create_user_engine_instance("openai-compat", "  Groq   Cloud ")
            self.assertEqual(created["engine_id"], "openai-compat-2")
            self.assertEqual(created["display_name"], "Groq Cloud")
            self.assertEqual(created["label"], "Groq Cloud")

            base_label = get_engine_spec("openai-compat").label
            with self.assertRaises(ValueError):
                sm.rename_user_engine_instance("openai-compat-2", base_label)

            renamed = sm.rename_user_engine_instance("openai-compat-2", "Groq Prod")
            self.assertEqual(renamed["display_name"], "Groq Prod")
            sm.rename_user_engine_instance("openai-compat", "OpenAI Main")
            self.assertEqual(sm.get_user_engine_instances()["openai-compat"]["display_name"], "OpenAI Main")
            sm.rename_user_engine_instance("openai-compat", "")
            self.assertNotIn("openai-compat", sm.get_user_engine_instances())

            # Seed credentials, options, role binding, and engine-*.db{,-wal,-shm}
            sm.save_engine_credentials("openai-compat-2", "endpoint_bearer", {"api_key": "sk-test"}, enabled=True)
            sm.save_user_model_binding("ENGINE_OPTIONS:openai-compat-2", "openai-compat-2", options={"base_url": "https://api.groq.com/openai/v1"})
            sm.save_user_model_binding("MODEL_ZEPHYR", "openai-compat-2", tech_model_id="llama-3.3-70b")
            eng_db = get_user_engine_db_path("u_crud", "openai-compat-2", users_root=tmp)
            os.makedirs(os.path.dirname(eng_db), exist_ok=True)
            for sfx in ("", "-wal", "-shm"):
                Path(eng_db + sfx).write_bytes(b"stub")

            # get_session_engine_id recognizes derived id in CHAT_ENGINE and engine_credentials
            chat_sm = EchoStateManager(user_id="u_crud", chat_id="chat_1", db_root_dir=tmp)
            sm.save_user_model_binding("CHAT_ENGINE", "openai-compat-2", tech_model_id="llama-3.3-70b")
            self.assertEqual(chat_sm.get_session_engine_id(), "openai-compat-2")
            sm.delete_user_model_binding("CHAT_ENGINE")
            self.assertEqual(chat_sm.get_session_engine_id(), "openai-compat-2")

            with self.assertRaisesRegex(ValueError, "cannot_delete_base_engine"):
                sm.delete_user_engine_instance("openai-compat")

            self.assertTrue(sm.delete_user_engine_instance("openai-compat-2"))
            self.assertNotIn("openai-compat-2", sm.get_user_engine_instances())
            self.assertIsNone(sm.get_engine_credentials("openai-compat-2"))
            bindings_after = sm.get_user_model_bindings()
            self.assertNotIn("ENGINE_OPTIONS:openai-compat-2", bindings_after)
            self.assertNotIn("MODEL_ZEPHYR", bindings_after)
            for sfx in ("", "-wal", "-shm"):
                self.assertFalse(os.path.exists(eng_db + sfx))


class TestRouterAndOverrides(unittest.TestCase):
    """Bloc 5 : EchoEngineRouter (forced vs per_user) & HUD."""

    def test_forced_mode_and_family_disable(self) -> None:
        forced_cfg = {
            "version": 2,
            "governance_mode": "forced",
            "enabled_engines": ["openai-compat"],
            "engine_instances": {"openai-compat-2": {"display_name": "Admin Groq"}},
            "pantheon": {
                "MODEL_ZEPHYR": {
                    "mode": "forced",
                    "engine_id": "openai-compat-2",
                    "model_id": "llama-3.3-70b",
                    "params": {},
                }
            },
        }
        with (
            mock.patch("engines.load_admin_models_config", return_value=forced_cfg),
            mock.patch("engines.is_admin_pantheon_explicit", return_value=True),
        ):
            eng, mspec, opts = EchoEngineRouter().resolve_binding("u1", "MODEL_ZEPHYR")
            self.assertEqual(eng.spec.engine_id, "openai-compat-2")
            self.assertEqual(mspec.id, "llama-3.3-70b")
            self.assertEqual(opts["_engine_display_name"], "Admin Groq")

        disabled_cfg = {**forced_cfg, "enabled_engines": ["gemini-aistudio"]}
        with (
            mock.patch("engines.load_admin_models_config", return_value=disabled_cfg),
            mock.patch("engines.is_admin_pantheon_explicit", return_value=True),
        ):
            with self.assertRaises(EngineRoleUnavailableError):
                EchoEngineRouter().resolve_binding("u1", "MODEL_ZEPHYR")

    def test_per_user_isolation_and_engine_dict_overrides(self) -> None:
        per_user_cfg = {
            "version": 2,
            "governance_mode": "per_user",
            "enabled_engines": ["openai-compat"],
            "engine_instances": {"openai-compat-2": {"display_name": "Admin Label Should Not Leak"}},
            "pantheon": {"MODEL_ZEPHYR": {"mode": "per_user", "engine_id": "openai-compat", "model_id": "", "params": {}}},
        }
        vault_key = base64.b64encode(os.urandom(32)).decode("ascii")
        with (
            mock.patch.dict(os.environ, {"ECHO_VAULT_ENCRYPTION_KEY": vault_key}, clear=False),
            tempfile.TemporaryDirectory() as tmp,
        ):
            sm_a = EchoStateManager(user_id="user_a", chat_id=None, db_root_dir=tmp)
            sm_b = EchoStateManager(user_id="user_b", chat_id=None, db_root_dir=tmp)
            sm_a.create_user_engine_instance("openai-compat", "Groq")
            sm_b.create_user_engine_instance("openai-compat", "OpenRouter")
            sm_a.save_engine_credentials("openai-compat-2", "endpoint_bearer", {"base_url": "https://api.groq.com/openai/v1", "api_key": "sk-a"}, enabled=True)
            sm_b.save_engine_credentials("openai-compat-2", "endpoint_bearer", {"base_url": "https://openrouter.ai/api/v1", "api_key": "sk-b"}, enabled=True)
            sm_a.save_user_model_binding("MODEL_ZEPHYR", "openai-compat-2", tech_model_id="llama-3-groq")
            sm_b.save_user_model_binding("MODEL_ZEPHYR", "openai-compat-2", tech_model_id="gpt-4o-or")

            with (
                mock.patch("engines.load_admin_models_config", return_value=per_user_cfg),
                mock.patch("engines.is_admin_pantheon_explicit", return_value=True),
            ):
                eng_a, m_a, opts_a = EchoEngineRouter().resolve_binding("user_a", "MODEL_ZEPHYR", users_root=tmp)
                eng_b, m_b, opts_b = EchoEngineRouter().resolve_binding("user_b", "MODEL_ZEPHYR", users_root=tmp)
            self.assertEqual(eng_a.spec.engine_id, "openai-compat-2")
            self.assertEqual(eng_b.spec.engine_id, "openai-compat-2")
            self.assertEqual(m_a.id, "llama-3-groq")
            self.assertEqual(m_b.id, "gpt-4o-or")
            self.assertEqual(opts_a["_engine_display_name"], "Groq")
            self.assertEqual(opts_b["_engine_display_name"], "OpenRouter")
            self.assertEqual(opts_a["_cred_user_id"], "user_a")
            self.assertEqual(opts_b["_cred_user_id"], "user_b")

        pub = get_engine_spec("openai-compat-2").to_public_dict()
        enriched = apply_admin_overrides_to_engine_dict(
            pub,
            {"enabled_engines": ["openai-compat"], "engine_instances": {"openai-compat-2": {"display_name": "Shared Groq"}}},
        )
        self.assertTrue(enriched["enabled"])
        self.assertEqual(enriched["display_name"], "Shared Groq")
        self.assertEqual(enriched["label"], "Shared Groq")


class TestBackendConsumers(unittest.TestCase):
    """Bloc 6 : Consommateurs backend (pricing, evals, bridge, filter, visual tool)."""

    def test_pricing_supports_derived_engines(self) -> None:
        self.assertTrue(echo_pricing.is_payg_engine("openai-compat-2"))
        self.assertFalse(echo_pricing.is_payg_engine("ollama-client-2"))
        self.assertEqual(echo_pricing.resolve_tech_model_id("openai-compat-2", "gpt-4o"), "gpt-4o")
        fake_cfg = {
            "models_dev_cache": {
                "gpt-4o": {"input_per_1m_usd": 2.5, "cached_per_1m_usd": 1.25, "output_per_1m_usd": 10.0}
            }
        }
        with mock.patch("echo_pricing.load_pricing_config", return_value=fake_cfg):
            cost = echo_pricing.compute_payg_cost_usd(
                "openai-compat-2", "gpt-4o", input_tokens=1000, cached_tokens=0, output_tokens=500
            )
            self.assertIsNotNone(cost)
            self.assertGreater(cost, 0.0)

    def test_evals_list_and_validate_derived_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = EchoStateManager(user_id="u_eval", chat_id=None, db_root_dir=tmp)
            sm.create_user_engine_instance("openai-compat", "Eval Groq")
            admin_cfg = {
                "version": 2,
                "governance_mode": "per_user",
                "enabled_engines": ["openai-compat"],
                "engine_instances": {},
                "pantheon": {},
            }
            with mock.patch("echo_evals.load_admin_models_config", return_value=admin_cfg):
                listed = echo_evals.list_eval_eligible_engines(user_id="u_eval", users_root=tmp)
            by_eid = {item["engine_id"]: item for item in listed}
            self.assertIn("openai-compat-2", by_eid)
            self.assertEqual(by_eid["openai-compat-2"]["label"], "Eval Groq")

        eid, lm, tech, runs, scenarios = echo_evals.validate_eval_run_request(
            "openai-compat-2", "MODEL_ZEPHYR", tech_model_id="llama-3"
        )
        self.assertEqual((eid, lm, tech), ("openai-compat-2", "MODEL_ZEPHYR", "llama-3"))
        self.assertGreaterEqual(len(scenarios), 1)
        self.assertEqual(runs, echo_evals.EVAL_DEFAULT_RUNS)
        with self.assertRaises(echo_evals.EvalValidationError):
            echo_evals.validate_eval_run_request("openai-compat-11", "MODEL_ZEPHYR", tech_model_id="llama-3")

    def test_eval_bridge_provision_copies_instances_and_options(self) -> None:
        vault_key = base64.b64encode(os.urandom(32)).decode("ascii")
        with (
            mock.patch.dict(os.environ, {"ECHO_VAULT_ENCRYPTION_KEY": vault_key}, clear=False),
            tempfile.TemporaryDirectory() as tmp,
        ):
            src_sm = EchoStateManager(user_id="actor_1", chat_id=None, db_root_dir=tmp)
            src_sm.create_user_engine_instance("openai-compat", "Bridge Groq")
            src_sm.create_user_engine_instance("ollama-client", "Local Ollama")
            src_sm.save_engine_credentials("openai-compat-2", "endpoint_bearer", {"api_key": "sk-bridge"}, enabled=True)
            src_sm.save_user_model_binding("ENGINE_OPTIONS:openai-compat-2", "openai-compat-2", options={"base_url": "https://api.groq.com/openai/v1"})
            src_sm.save_user_model_binding("ENGINE_OPTIONS:ollama-client-2", "ollama-client-2", options={"base_url": "http://localhost:11434"})

            fake_users = SimpleNamespace(insert_new_user=mock.AsyncMock(return_value=None), delete_user_by_id=mock.AsyncMock(return_value=None))
            with mock.patch("echo_eval_bridge._get_users_model", return_value=fake_users):
                tmp_uid = asyncio.run(
                    echo_eval_bridge._provision_temp_user(
                        "tok123", "actor_1", ["openai-compat-2"], users_root=tmp
                    )
                )
            dst_sm = EchoStateManager(user_id=tmp_uid, chat_id=None, db_root_dir=tmp)
            dst_instances = dst_sm.get_user_engine_instances()
            self.assertEqual(set(dst_instances.keys()), {"openai-compat-2"})
            self.assertEqual(dst_instances["openai-compat-2"]["display_name"], "Bridge Groq")
            dst_bindings = dst_sm.get_user_model_bindings()
            self.assertIn("ENGINE_OPTIONS:openai-compat-2", dst_bindings)
            self.assertNotIn("ENGINE_OPTIONS:ollama-client-2", dst_bindings)

    def test_build_environment_domain_accepts_derived_engine(self) -> None:
        mod = _load_module_from_path("test_build_env_domain_mod", "11-owui-filters/build_environment_domain.py")
        self.assertTrue(hasattr(mod, "is_known_engine_id"))
        flt = mod.Filter()
        with (
            mock.patch.object(mod, "ensure_echo_session_environment"),
            mock.patch.object(mod, "is_admin_pantheon_explicit", return_value=False),
            mock.patch.object(mod.EchoStateManager, "set_session_engine_id") as set_mock,
        ):
            asyncio.run(
                flt.inlet(
                    {"chat_id": "c1"},
                    __user__={"id": "u1"},
                    __metadata__={"chat_id": "c1", "echo_engine_id": "openai-compat-2"},
                )
            )
            set_mock.assert_called_once_with("openai-compat-2", only_if_unset=True)

    def test_universal_visual_generator_fallbacks_when_locked_instance_deleted(self) -> None:
        uvg = _load_module_from_path("test_uvg_mod", "12-owui-tools/universal_visual_generator.py")
        tools = uvg.Tools()
        fake_sm = mock.MagicMock()
        fake_sm.get_thread_history.return_value = []
        fallback_engine = SimpleNamespace(spec=SimpleNamespace(engine_id="gemini-codeassist"))
        fallback_spec = SimpleNamespace(id="gemini-3-pro-image")

        with (
            mock.patch.object(uvg, "EchoStateManager", return_value=fake_sm),
            mock.patch.object(uvg, "get_subagent_meta", return_value={"status": "done", "backend_engine_id": "openai-compat-2"}),
            mock.patch.object(
                uvg.EchoEngineRouter,
                "resolve_binding",
                side_effect=[
                    EngineRoleUnavailableError("MODEL_HEPHAESTUS", "image_gen", "openai-compat-2"),
                    (fallback_engine, fallback_spec, {}),
                ],
            ) as resolve_mock,
            mock.patch.object(tools, "_load_reference_images", new=mock.AsyncMock(return_value=([], [], "stop_after_fallback"))),
        ):
            res = asyncio.run(
                tools.generate_image(
                    "A blue cat",
                    "bluecat",
                    sub_sid="dlg_img_1234",
                    __user__={"id": "u1"},
                    __metadata__={"chat_id": "c1"},
                )
            )
        self.assertEqual(resolve_mock.call_count, 2)
        fake_sm.get_thread_history.assert_called_once_with("dlg_img_1234", engine_id="gemini-codeassist")
        self.assertIsInstance(res, dict)


class TestEngineShortNameAndStatusDisplay(unittest.TestCase):
    """Bloc 7 : short_name canonique, rejet vide, format_logical_model_label & format_model_status_display."""

    def test_canonical_short_names_and_non_empty_validation(self) -> None:
        expected = {
            "gemini-vertex": "Vertex AI",
            "gemini-codeassist": "Code Assist",
            "gemini-aistudio": "AI Studio",
            "ollama-client": "Ollama",
            "openai-compat": "Compat OpenAI",
            "microsoft-edgetts": "Edge TTS",
        }
        discovered = discover_engines(force=True)
        for eid, short_name in expected.items():
            self.assertEqual(discovered[eid].short_name, short_name)
        for bad_short_name in ("", "   "):
            with self.assertRaises(ValueError):
                EngineSpec(
                    engine_id="invalid-short-name",
                    label="Invalid Short Name",
                    short_name=bad_short_name,
                    roles=frozenset({ROLE_CHAT}),
                    models={},
                    default_role_models={},
                )

    def test_format_logical_model_label(self) -> None:
        self.assertEqual(format_logical_model_label("MODEL_ZEPHYR:high", "fr"), "Zéphyr")
        self.assertEqual(format_logical_model_label("MODEL_UNKNOWN_KEY", "fr"), "MODEL_UNKNOWN_KEY")

    def test_format_model_status_display_variants(self) -> None:
        thinking = ThinkingSpec(mode="levels", mapping={"low": "LOW", "high": "HIGH"}, default_level="high")
        tiers = ServiceTierSpec(
            tiers=("standard", "flex"),
            default_tier="standard",
            auto_cascade=("standard",),
            wire_map={"standard": "STANDARD", "flex": "FLEX"},
        )

        vertex_spec = EngineSpec(
            engine_id="gemini-vertex",
            label="Google Vertex AI (OAuth2)",
            short_name="Vertex AI",
            roles=frozenset({ROLE_CHAT}),
            models={},
            default_role_models={},
            service_tiers=tiers,
            model_selection_mode="dynamic_freeform",
        )
        vertex_model = ModelSpec(id="gemini-3.8-flash", label="Gemini 3.8 Flash", roles=frozenset({ROLE_CHAT}), thinking=thinking)
        router_a = SimpleNamespace(
            resolve_binding=lambda *a, **kw: (
                SimpleNamespace(spec=vertex_spec),
                vertex_model,
                {"thinking_level": "high", "service_tier": "standard"},
            )
        )
        self.assertEqual(
            format_model_status_display(router_a, "u1", "MODEL_ZEPHYR:high", lang="fr"),
            "Zéphyr · Vertex AI - gemini-3.8-flash - high - standard",
        )

        compat_spec = EngineSpec(
            engine_id="openai-compat-2",
            label="OpenAI Compatible #2",
            short_name="Compat OpenAI #2",
            roles=frozenset({ROLE_CHAT}),
            models={},
            default_role_models={},
        )
        compat_model = ModelSpec(id="gpt-5.4", label="GPT-5.4", roles=frozenset({ROLE_CHAT}), thinking=thinking)
        router_b = SimpleNamespace(resolve_binding=lambda *a, **kw: (SimpleNamespace(spec=compat_spec), compat_model, {"thinking_level": "high"}))
        self.assertEqual(
            format_model_status_display(router_b, "u1", "MODEL_PROMETHEUS", lang="fr"),
            "Prométhée · Compat OpenAI #2 - gpt-5.4 - high",
        )

        ollama_spec = EngineSpec(
            engine_id="ollama-client",
            label="Ollama (Réseau)",
            short_name="Ollama",
            roles=frozenset({ROLE_CHAT}),
            models={},
            default_role_models={},
        )
        ollama_model = ModelSpec(id="llama3.3", label="Llama 3.3", roles=frozenset({ROLE_CHAT}), thinking=None)
        router_c = SimpleNamespace(resolve_binding=lambda *a, **kw: (SimpleNamespace(spec=ollama_spec), ollama_model, {}))
        self.assertEqual(
            format_model_status_display(router_c, "u1", "MODEL_ZEPHYR", lang="fr"),
            "Zéphyr · Ollama - llama3.3",
        )

        def _raise_binding(*_args, **_kwargs):
            raise RuntimeError("binding_failed")

        router_d = SimpleNamespace(resolve_binding=_raise_binding)
        self.assertEqual(format_model_status_display(router_d, "u1", "MODEL_ZEPHYR", lang="fr"), "Zéphyr")


if __name__ == "__main__":
    unittest.main()
