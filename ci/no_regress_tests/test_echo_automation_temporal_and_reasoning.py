# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires : variables temporelles d'automatisation, repli Filter.inlet et séparateur reasoning_content."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
PIPES_DIR = REPO_ROOT / "10-owui-pipes"
OWUI_BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
from echo_constants import MODEL_APOLLO  # noqa: E402
from echo_gemini_client import EchoGeminiClient  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def _install_open_webui_stubs() -> None:
    """Fournit des stubs minimaux open_webui.* (automations + echo_orchestrator) hors conteneur."""
    def _noop(*args, **kwargs):
        return None

    async def _async_none(*args, **kwargs):
        return None

    class _DummyClass:
        pass

    mod_root = types.ModuleType("open_webui")
    mod_root.__path__ = []

    mod_constants = types.ModuleType("open_webui.constants")
    mod_constants.ERROR_MESSAGES = SimpleNamespace(DEFAULT=lambda err="": str(err))

    mod_events = types.ModuleType("open_webui.events")
    mod_events.EVENTS = SimpleNamespace()
    mod_events.build_event = _noop
    mod_events.publish_event = _async_none

    mod_internal = types.ModuleType("open_webui.internal")
    mod_internal.__path__ = []
    mod_internal_db = types.ModuleType("open_webui.internal.db")
    mod_internal_db.get_async_db = _noop

    mod_models = types.ModuleType("open_webui.models")
    mod_models.__path__ = []

    mod_automations_m = types.ModuleType("open_webui.models.automations")
    mod_automations_m.AutomationModel = _DummyClass
    mod_automations_m.AutomationRuns = _DummyClass
    mod_automations_m.Automations = _DummyClass

    mod_chats_m = types.ModuleType("open_webui.models.chats")

    class _DummyChats:
        @staticmethod
        async def get_chat_by_id_and_user_id(*args, **kwargs):
            return None

        @staticmethod
        async def get_chat_list_by_user_id_and_tag_name(*args, **kwargs):
            return []

    mod_chats_m.ChatForm = _DummyClass
    mod_chats_m.Chats = _DummyChats
    mod_chats_m.is_internal_chat = lambda *args, **kwargs: False

    mod_chat_msgs_m = types.ModuleType("open_webui.models.chat_messages")
    mod_chat_msgs_m.ChatMessages = _DummyClass

    mod_config_m = types.ModuleType("open_webui.models.config")

    class _DummyConfig:
        @staticmethod
        async def get(key, *args, **kwargs):
            return None

    mod_config_m.Config = _DummyConfig

    mod_folders_m = types.ModuleType("open_webui.models.folders")
    mod_folders_m.Folders = _DummyClass
    mod_folders_m.FolderForm = _DummyClass

    mod_users_m = types.ModuleType("open_webui.models.users")
    mod_users_m.Users = _DummyClass

    mod_tags_m = types.ModuleType("open_webui.models.tags")
    mod_tags_m.Tags = _DummyClass

    mod_cal_m = types.ModuleType("open_webui.models.calendar")
    mod_cal_m.CalendarEvents = _DummyClass

    mod_tools = types.ModuleType("open_webui.tools")
    mod_tools.__path__ = []
    mod_builtin = types.ModuleType("open_webui.tools.builtin")
    for fn_name in (
        "search_calendar_events",
        "create_calendar_event",
        "update_calendar_event",
        "delete_calendar_event",
        "create_automation",
        "update_automation",
        "toggle_automation",
        "delete_automation",
        "create_tasks",
        "update_task",
        "_get_user_tz",
        "_ns_to_dt",
    ):
        setattr(mod_builtin, fn_name, _noop)
    mod_builtin.TaskItem = _DummyClass

    mod_utils = types.ModuleType("open_webui.utils")
    mod_utils.__path__ = []

    mod_auth_u = types.ModuleType("open_webui.utils.auth")
    mod_auth_u.create_token = lambda *args, **kwargs: "dummy-token"

    mod_misc_u = types.ModuleType("open_webui.utils.misc")
    mod_misc_u.parse_duration = _noop

    mod_models_u = types.ModuleType("open_webui.utils.models")
    mod_models_u.get_all_models = _async_none

    mod_recurrence_u = types.ModuleType("open_webui.utils.recurrence")
    mod_recurrence_u._resolve_tz = lambda tz_name: timezone.utc if tz_name == "UTC" else None
    mod_recurrence_u.next_n_runs_ns = _noop
    mod_recurrence_u.next_run_ns = _noop
    mod_recurrence_u.rrule_interval_seconds = _noop
    mod_recurrence_u.validate_rrule = _noop

    mod_task_u = types.ModuleType("open_webui.utils.task")
    mod_task_u.prompt_template = lambda tpl, **kw: tpl

    mod_tether_u = types.ModuleType("open_webui.utils.tether")
    mod_tether_u.get_terminal_connections = _async_none
    mod_tether_u.get_terminal_client = _noop

    mod_terminals_u = types.ModuleType("open_webui.utils.terminals")
    mod_terminals_u.get_terminal_server_url = _noop

    mod_channels_u = types.ModuleType("open_webui.utils.channels")
    mod_channels_u.extract_mentions = lambda content: []
    mod_channels_u.replace_mentions = lambda content: content

    mod_chat_id_u = types.ModuleType("open_webui.utils.chat_id")
    mod_chat_id_u.is_saved_chat_id = lambda *args, **kwargs: True

    mod_echo = types.ModuleType("open_webui.echo")
    mod_echo.__path__ = []
    mod_echo_runtime = types.ModuleType("open_webui.echo.runtime")
    mod_echo_runtime.ensure_echo_sys_path = lambda: str(LIBS_DIR)

    for name, mod in (
        ("open_webui", mod_root),
        ("open_webui.constants", mod_constants),
        ("open_webui.events", mod_events),
        ("open_webui.internal", mod_internal),
        ("open_webui.internal.db", mod_internal_db),
        ("open_webui.models", mod_models),
        ("open_webui.models.automations", mod_automations_m),
        ("open_webui.models.chats", mod_chats_m),
        ("open_webui.models.chat_messages", mod_chat_msgs_m),
        ("open_webui.models.config", mod_config_m),
        ("open_webui.models.folders", mod_folders_m),
        ("open_webui.models.users", mod_users_m),
        ("open_webui.models.tags", mod_tags_m),
        ("open_webui.models.calendar", mod_cal_m),
        ("open_webui.tools", mod_tools),
        ("open_webui.tools.builtin", mod_builtin),
        ("open_webui.utils", mod_utils),
        ("open_webui.utils.auth", mod_auth_u),
        ("open_webui.utils.misc", mod_misc_u),
        ("open_webui.utils.models", mod_models_u),
        ("open_webui.utils.recurrence", mod_recurrence_u),
        ("open_webui.utils.task", mod_task_u),
        ("open_webui.utils.tether", mod_tether_u),
        ("open_webui.utils.terminals", mod_terminals_u),
        ("open_webui.utils.channels", mod_channels_u),
        ("open_webui.utils.chat_id", mod_chat_id_u),
        ("open_webui.echo", mod_echo),
        ("open_webui.echo.runtime", mod_echo_runtime),
    ):
        sys.modules[name] = mod

    if importlib.util.find_spec("pybase64") is None and "pybase64" not in sys.modules:
        sys.modules["pybase64"] = base64


def _load_module_from_file(mod_name: str, file_path: Path):
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    _install_open_webui_stubs()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeSSEResponse:
    """Réponse HTTP SSE simulée pour StreamProcessor.process."""

    def __init__(self, payloads: list[dict]) -> None:
        self._chunks = [
            f"data: {json.dumps(p)}\n\n".encode("utf-8")
            for p in payloads
        ]

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class TestAutomationPromptVariables(unittest.IsolatedAsyncioTestCase):
    """Vérifie _build_automation_prompt_variables et _build_chat_completion_form_data."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.automations_mod = _load_module_from_file(
            "open_webui.utils.automations",
            OWUI_BACKEND_DIR / "open_webui" / "utils" / "automations.py",
        )

    def test_valid_user_timezone_and_identity_fields(self) -> None:
        tz_paris = timezone(timedelta(hours=2))
        fixed_utc = datetime(2026, 7, 15, 10, 30, 45, tzinfo=timezone.utc)

        class _FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_utc.astimezone(tz) if tz is not None else fixed_utc

        user = SimpleNamespace(
            name="Alice",
            email="alice@example.com",
            timezone="Europe/Paris",
            info={},
        )
        with (
            mock.patch.object(self.automations_mod, "_resolve_tz", return_value=tz_paris),
            mock.patch.object(self.automations_mod, "datetime", _FixedDatetime),
        ):
            variables = self.automations_mod._build_automation_prompt_variables(user)

        self.assertEqual(variables["{{CURRENT_TIMEZONE}}"], "Europe/Paris")
        self.assertRegex(variables["{{CURRENT_DATETIME}}"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(variables["{{CURRENT_DATETIME}}"], "2026-07-15 12:30:45")
        self.assertEqual(variables["{{CURRENT_DATE}}"], "2026-07-15")
        self.assertEqual(variables["{{CURRENT_TIME}}"], "12:30:45")
        self.assertEqual(variables["{{CURRENT_WEEKDAY}}"], "Wednesday")
        self.assertEqual(variables["{{USER_NAME}}"], "Alice")
        self.assertEqual(variables["{{USER_EMAIL}}"], "alice@example.com")

    def test_invalid_user_timezone_falls_back_to_tz_env(self) -> None:
        user = SimpleNamespace(
            name="Bob",
            email="bob@example.com",
            timezone="Mars/Olympus_Mons",
            info=None,
        )
        with (
            mock.patch.object(self.automations_mod, "_resolve_tz", return_value=None),
            mock.patch.dict(os.environ, {"TZ": "UTC"}, clear=False),
        ):
            variables = self.automations_mod._build_automation_prompt_variables(user)

        self.assertEqual(variables["{{CURRENT_TIMEZONE}}"], "UTC")
        self.assertRegex(variables["{{CURRENT_DATETIME}}"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def test_user_location_included_only_when_present(self) -> None:
        user_with_loc = SimpleNamespace(
            name="Alice",
            email="alice@example.com",
            timezone="UTC",
            info={"location": "Lyon, FR"},
        )
        user_without_loc = SimpleNamespace(
            name="Alice",
            email="alice@example.com",
            timezone="UTC",
            info={},
        )
        with mock.patch.object(self.automations_mod, "_resolve_tz", return_value=timezone.utc):
            vars_with = self.automations_mod._build_automation_prompt_variables(user_with_loc)
            vars_without = self.automations_mod._build_automation_prompt_variables(user_without_loc)

        self.assertEqual(vars_with.get("{{USER_LOCATION}}"), "Lyon, FR")
        self.assertNotIn("{{USER_LOCATION}}", vars_without)

    async def test_build_chat_completion_form_data_includes_variables(self) -> None:
        app = SimpleNamespace(state=SimpleNamespace(MODELS={}))
        automation = SimpleNamespace(id="auto-42", name="Daily Digest")
        user = SimpleNamespace(
            id="u1",
            name="Alice",
            email="alice@example.com",
            timezone="Europe/Paris",
            info={"location": "Lyon, FR"},
            settings=SimpleNamespace(ui={"memory": False}),
        )
        with (
            mock.patch.object(self.automations_mod, "_resolve_tz", return_value=timezone(timedelta(hours=2))),
            mock.patch.object(self.automations_mod.Config, "get", new=mock.AsyncMock(return_value=None)),
        ):
            form_data = await self.automations_mod._build_chat_completion_form_data(
                app=app,
                automation=automation,
                user=user,
                chat_id="chat-auto-1",
                assistant_msg_id="asst-1",
                parent_id="user-1",
                user_message={"id": "user-1", "role": "user", "content": "Run"},
                prompt="Run",
                model_id="echo-orchestrator",
            )

        self.assertIn("variables", form_data)
        self.assertEqual(form_data["variables"]["{{CURRENT_TIMEZONE}}"], "Europe/Paris")
        self.assertRegex(
            form_data["variables"]["{{CURRENT_DATETIME}}"],
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$",
        )


class TestNewContextFilterTemporalFallback(unittest.IsolatedAsyncioTestCase):
    """Vérifie la résolution et le repli temporel dans Filter.inlet (new_context_filter.py)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.filter_mod = _load_module_from_file(
            "echo_test_new_context_filter_temporal",
            FILTERS_DIR / "new_context_filter.py",
        )

    @staticmethod
    def _fake_zoneinfo_factory(name: str):
        mapping = {
            "America/New_York": timezone(timedelta(hours=-5)),
            "Europe/Paris": timezone(timedelta(hours=1)),
            "UTC": timezone.utc,
        }
        if name in mapping:
            return mapping[name]
        raise KeyError(f"Unknown timezone: {name}")

    @staticmethod
    def _extract_temporal_block(body: dict) -> str:
        draft = body["metadata"]["_echo_user_parts_draft"]
        for part in draft:
            txt = part.get("text", "") if isinstance(part, dict) else ""
            if 'id="AEC_temporalite"' in txt:
                return txt
        raise AssertionError("Bloc AEC_temporalite absent de _echo_user_parts_draft")

    async def _run_inlet(self, user: dict, variables: dict | None = None, tz_env: str | None = None) -> dict:
        flt = self.filter_mod.Filter()
        meta: dict = {}
        if variables is not None:
            meta["variables"] = variables
        body = {
            "messages": [{"id": "u-msg-1", "role": "user", "content": "Bonjour"}],
            "metadata": meta,
        }
        env_patch = {"TZ": tz_env} if tz_env is not None else {}
        with mock.patch.dict(os.environ, env_patch, clear=False):
            if tz_env is None:
                os.environ.pop("TZ", None)
            with (
                mock.patch.object(self.filter_mod, "resolve_active_channel_context", return_value=None),
                mock.patch("zoneinfo.ZoneInfo", side_effect=self._fake_zoneinfo_factory),
            ):
                return await flt.inlet(body, __user__=user, __metadata__=meta)

    async def test_missing_variables_uses_user_timezone(self) -> None:
        body = await self._run_inlet(
            user={"id": "u1", "name": "Alice", "timezone": "America/New_York"},
            variables=None,
        )
        temporal_xml = self._extract_temporal_block(body)
        self.assertIn('<horodatage fuseau="America/New_York">', temporal_xml)
        m = re.search(r'<horodatage fuseau="America/New_York">(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})</horodatage>', temporal_xml)
        self.assertIsNotNone(m, f"Horodatage invalide dans : {temporal_xml}")
        self.assertNotIn("Inconnu", temporal_xml)
        self.assertNotEqual(body["metadata"]["_echo_env_info"]["date_et_heure"], "Inconnu")
        self.assertEqual(body["metadata"]["_echo_env_info"]["timezone"], "America/New_York")

    async def test_missing_variables_and_missing_user_tz_falls_back_to_utc(self) -> None:
        body = await self._run_inlet(
            user={"id": "u1", "name": "Alice"},
            variables=None,
            tz_env=None,
        )
        temporal_xml = self._extract_temporal_block(body)
        self.assertIn('<horodatage fuseau="UTC">', temporal_xml)
        self.assertRegex(body["metadata"]["_echo_env_info"]["date_et_heure"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertNotEqual(body["metadata"]["_echo_env_info"]["date_et_heure"], "Inconnu")

    async def test_explicit_variables_preserved_without_overwrite(self) -> None:
        body = await self._run_inlet(
            user={"id": "u1", "name": "Alice", "timezone": "America/New_York"},
            variables={
                "{{CURRENT_DATETIME}}": "2026-12-07 09:00:00",
                "{{CURRENT_TIMEZONE}}": "Europe/Paris",
            },
        )
        temporal_xml = self._extract_temporal_block(body)
        self.assertIn('<horodatage fuseau="Europe/Paris">2026-12-07 09:00:00</horodatage>', temporal_xml)
        self.assertEqual(body["metadata"]["_echo_env_info"]["date_et_heure"], "2026-12-07 09:00:00")
        self.assertEqual(body["metadata"]["_echo_env_info"]["timezone"], "Europe/Paris")

    async def test_inconnu_and_invalid_tz_variables_fall_back_to_utc_real_datetime(self) -> None:
        body = await self._run_inlet(
            user={"id": "u1", "name": "Alice"},
            variables={
                "{{CURRENT_DATETIME}}": "Inconnu",
                "{{CURRENT_TIMEZONE}}": "Invalid/TZ",
            },
        )
        temporal_xml = self._extract_temporal_block(body)
        self.assertIn('<horodatage fuseau="UTC">', temporal_xml)
        self.assertNotIn("Inconnu", temporal_xml)
        self.assertRegex(body["metadata"]["_echo_env_info"]["date_et_heure"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


class TestOrchestratorReasoningCascadeSeparator(unittest.IsolatedAsyncioTestCase):
    """Vérifie la séparation des blocs reasoning_content lors des cascades Pipe.pipe."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.orch_mod = _load_module_from_file(
            "echo_test_orchestrator_reasoning",
            PIPES_DIR / "echo_orchestrator.py",
        )

    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        users_root = str(Path(self._tmp_dir.name) / "users")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "ECHO_VAULT_ENCRYPTION_KEY": "test-vault-key-reasoning-sep",
                "ECHO_AUTH_ENCRYPTION_KEY": "test-auth-key-reasoning-sep",
            },
        )
        self._env_patch.start()
        self._attr_patches = [
            mock.patch.object(mod, "ECHO_USERS_ROOT", users_root)
            for mod in (echo_constants, echo_paths, echo_state_manager, echo_db_schema)
        ]
        for p in self._attr_patches:
            p.start()

        self.user_id = "user_reasoning_test"
        self.chat_id = "chat_reasoning_test"
        echo_db_schema.ensure_db(
            echo_paths.get_echo_identity_db_path(self.user_id),
            echo_db_schema.DB_KIND_IDENTITY,
        )
        echo_db_schema.ensure_db(
            echo_paths.get_echo_session_db_path(self.user_id, self.chat_id),
            echo_db_schema.DB_KIND_SESSION,
        )

    def tearDown(self) -> None:
        for p in reversed(self._attr_patches):
            p.stop()
        self._env_patch.stop()
        self._tmp_dir.cleanup()

    async def _run_pipe_with_sse_turns(self, sse_turns: list[list[dict]]) -> list:
        turn_iter = iter(sse_turns)

        async def _fake_stream(
            target_model,
            payload,
            user_id,
            events=None,
            process_callback=None,
            chat_id=None,
            enable_paid_credits=False,
            **_kwargs,
        ):
            payloads = next(turn_iter)
            if process_callback is not None:
                resp = _FakeSSEResponse(payloads)
                async for out in process_callback(resp):
                    yield out
            else:
                for p in payloads:
                    yield p

        pipe = self.orch_mod.Pipe()
        user_valves = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_APOLLO)
        user = {"id": self.user_id, "name": "Alice", "valves": user_valves}
        body = {
            "chat_id": self.chat_id,
            "messages": [{"id": "u-msg-1", "role": "user", "content": "Analyse ce contexte."}],
        }
        metadata = {
            "chat_id": self.chat_id,
            "user_message_id": "u-msg-1",
            "message_id": "a-msg-1",
        }

        outputs = []
        with (
            mock.patch.object(
                self.orch_mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ),
            mock.patch.object(EchoGeminiClient, "stream", side_effect=_fake_stream),
        ):
            async for item in pipe.pipe(body, __user__=user, __metadata__=metadata):
                outputs.append(item)
        return outputs

    @staticmethod
    def _collect_reasoning_text(outputs: list) -> str:
        chunks = []
        for item in outputs:
            if isinstance(item, dict):
                choices = item.get("choices")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    delta = choices[0].get("delta")
                    if isinstance(delta, dict) and delta.get("reasoning_content"):
                        chunks.append(delta["reasoning_content"])
        return "".join(chunks)

    @staticmethod
    def _collect_visible_text(outputs: list) -> str:
        return "".join(item for item in outputs if isinstance(item, str))

    @staticmethod
    def _ncl_escalation_frame(target_model: str = MODEL_APOLLO) -> dict:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "adapt_cognition",
                                    "args": {
                                        "target_model": target_model,
                                        "transition_plan": "1) Objectif\n2) Etat\n3) Strategie\n4) Contraintes",
                                    },
                                },
                                "thoughtSignature": "sig-zephyr-esc-1",
                            }
                        ]
                    },
                    "finishReason": "STOP",
                }
            ]
        }

    async def test_escalation_without_text_inserts_single_separator(self) -> None:
        zephyr_frames = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "thought": True,
                                    "text": "Faisons cet appel immédiatement. Aucun autre outil en parallèle.",
                                }
                            ]
                        }
                    }
                ]
            },
            self._ncl_escalation_frame(MODEL_APOLLO),
        ]
        apollo_frames = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "thought": True,
                                    "text": "The temporal context marker indicates current time.",
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Réponse finale Apollo."}]},
                        "finishReason": "STOP",
                    }
                ]
            },
        ]

        outputs = await self._run_pipe_with_sse_turns([zephyr_frames, apollo_frames])
        reasoning = self._collect_reasoning_text(outputs)
        self.assertIn(
            "Faisons cet appel immédiatement. Aucun autre outil en parallèle.\n\n---\n\nThe temporal context marker",
            reasoning,
        )
        self.assertEqual(reasoning.count("\n\n---\n\n"), 1)
        self.assertEqual(self._collect_visible_text(outputs), "Réponse finale Apollo.")

    async def test_escalation_with_visible_text_preamble_inserts_no_separator(self) -> None:
        zephyr_frames = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Pensée initiale Zephyr."},
                                {"text": "Préambule visible avant transfert. "},
                            ]
                        }
                    }
                ]
            },
            self._ncl_escalation_frame(MODEL_APOLLO),
        ]
        apollo_frames = [
            {
                "candidates": [
                    {
                        "content": {"parts": [{"thought": True, "text": "Pensée Apollo post-texte."}]}
                    }
                ]
            },
            {
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Suite Apollo."}]},
                        "finishReason": "STOP",
                    }
                ]
            },
        ]

        outputs = await self._run_pipe_with_sse_turns([zephyr_frames, apollo_frames])
        reasoning = self._collect_reasoning_text(outputs)
        self.assertNotIn("\n\n---\n\n", reasoning)
        self.assertEqual(reasoning, "Pensée initiale Zephyr.Pensée Apollo post-texte.")
        self.assertIn("Préambule visible avant transfert. ", self._collect_visible_text(outputs))

    async def test_escalation_when_target_has_no_thoughts_emits_no_orphan_separator(self) -> None:
        zephyr_frames = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"thought": True, "text": "Pensée Zephyr uniquement."}]
                        }
                    }
                ]
            },
            self._ncl_escalation_frame(MODEL_APOLLO),
        ]
        apollo_frames = [
            {
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Réponse directe sans réflexion."}]},
                        "finishReason": "STOP",
                    }
                ]
            }
        ]

        outputs = await self._run_pipe_with_sse_turns([zephyr_frames, apollo_frames])
        reasoning = self._collect_reasoning_text(outputs)
        self.assertEqual(reasoning, "Pensée Zephyr uniquement.")
        self.assertNotIn("\n\n---\n\n", reasoning)

    async def test_single_turn_with_stop_empty_chunk_emits_no_separator(self) -> None:
        zephyr_frames = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Pensée tour unique."},
                                {"text": "Réponse tour unique."},
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ]
            }
        ]

        outputs = await self._run_pipe_with_sse_turns([zephyr_frames])
        reasoning = self._collect_reasoning_text(outputs)
        self.assertEqual(reasoning, "Pensée tour unique.")
        self.assertNotIn("\n\n---\n\n", reasoning)
        self.assertEqual(self._collect_visible_text(outputs), "Réponse tour unique.")
