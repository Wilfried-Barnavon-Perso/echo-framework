# -*- coding: utf-8 -*-
"""Tests d'intégration contextuelle des outils consolidés (Lot 3)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Literal, Optional
from unittest import mock

from pydantic import BaseModel, Field

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))


def _ensure_open_webui_stubs() -> None:
    """Installe des stubs minimaux open_webui.* hors conteneur Docker."""
    if "open_webui.tools.builtin" in sys.modules:
        builtin_mod = sys.modules["open_webui.tools.builtin"]
        existing = getattr(builtin_mod, "TaskItem", None)
        if isinstance(existing, type) and issubclass(existing, BaseModel):
            return

    async def _async_noop(*args, **kwargs):
        return json.dumps({"status": "success"})

    class _TaskItem(BaseModel):
        id: Optional[str] = Field(None, description="Task ID")
        content: str = Field(..., description="Task content")
        status: Literal[
            "pending", "in_progress", "completed", "cancelled"
        ] = Field("pending", description="Status")

    class _FolderForm:
        def __init__(self, name: str = ""):
            self.name = name

    class _FakeSio:
        async def emit(self, *args, **kwargs):
            return None

    class _FakeChats:
        @staticmethod
        def get_chat_by_id(chat_id: str):
            return None

        @staticmethod
        def update_chat_by_id(chat_id: str, data: dict):
            return None

        @staticmethod
        def get_chat_metadata_by_id(chat_id: str):
            return None

    mod_root = sys.modules.get("open_webui") or types.ModuleType("open_webui")
    mod_tools = sys.modules.get("open_webui.tools") or types.ModuleType(
        "open_webui.tools"
    )
    mod_builtin = sys.modules.get(
        "open_webui.tools.builtin"
    ) or types.ModuleType("open_webui.tools.builtin")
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
    ):
        if not hasattr(mod_builtin, fn_name):
            setattr(mod_builtin, fn_name, _async_noop)
    mod_builtin._get_user_tz = getattr(
        mod_builtin, "_get_user_tz", lambda user_dict: "UTC"
    )
    mod_builtin._ns_to_dt = getattr(
        mod_builtin, "_ns_to_dt", lambda ns, tz: f"ts:{ns}"
    )
    mod_builtin.TaskItem = _TaskItem

    mod_models = sys.modules.get("open_webui.models") or types.ModuleType(
        "open_webui.models"
    )
    mod_folders = sys.modules.get(
        "open_webui.models.folders"
    ) or types.ModuleType("open_webui.models.folders")
    mod_folders.Folders = getattr(mod_folders, "Folders", object)
    mod_folders.FolderForm = _FolderForm
    mod_tags = sys.modules.get("open_webui.models.tags") or types.ModuleType(
        "open_webui.models.tags"
    )
    mod_tags.Tags = getattr(mod_tags, "Tags", object)
    mod_chats = sys.modules.get("open_webui.models.chats") or types.ModuleType(
        "open_webui.models.chats"
    )
    mod_chats.Chats = _FakeChats
    mod_chats.is_internal_chat = getattr(
        mod_chats, "is_internal_chat", lambda *a, **kw: False
    )
    mod_chat_msgs = sys.modules.get(
        "open_webui.models.chat_messages"
    ) or types.ModuleType("open_webui.models.chat_messages")
    mod_chat_msgs.ChatMessages = getattr(mod_chat_msgs, "ChatMessages", object)
    mod_auto = sys.modules.get(
        "open_webui.models.automations"
    ) or types.ModuleType("open_webui.models.automations")
    mod_auto.Automations = getattr(mod_auto, "Automations", object)
    mod_cal = sys.modules.get(
        "open_webui.models.calendar"
    ) or types.ModuleType("open_webui.models.calendar")
    mod_cal.CalendarEvents = getattr(mod_cal, "CalendarEvents", object)
    mod_utils = sys.modules.get("open_webui.utils") or types.ModuleType(
        "open_webui.utils"
    )
    mod_chat_id = sys.modules.get(
        "open_webui.utils.chat_id"
    ) or types.ModuleType("open_webui.utils.chat_id")
    mod_chat_id.is_saved_chat_id = lambda cid: bool(cid) and not str(
        cid
    ).startswith("local:")
    mod_socket = sys.modules.get("open_webui.socket") or types.ModuleType(
        "open_webui.socket"
    )
    mod_socket_main = sys.modules.get(
        "open_webui.socket.main"
    ) or types.ModuleType("open_webui.socket.main")
    mod_socket_main.sio = _FakeSio()
    mod_socket_main.get_event_emitter = lambda *a, **kw: None

    for k, v in {
        "open_webui": mod_root,
        "open_webui.tools": mod_tools,
        "open_webui.tools.builtin": mod_builtin,
        "open_webui.models": mod_models,
        "open_webui.models.folders": mod_folders,
        "open_webui.models.tags": mod_tags,
        "open_webui.models.chats": mod_chats,
        "open_webui.models.chat_messages": mod_chat_msgs,
        "open_webui.models.automations": mod_auto,
        "open_webui.models.calendar": mod_cal,
        "open_webui.utils": mod_utils,
        "open_webui.utils.chat_id": mod_chat_id,
        "open_webui.socket": mod_socket,
        "open_webui.socket.main": mod_socket_main,
    }.items():
        sys.modules[k] = v


def _load_module_from_path(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, str(file_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_ISOLATION_GUARD = ModuleIsolationGuard()
_orch_mod = None
_planner_mod = None
_explorer_mod = None
_code_mod = None
_gen_mod = None


def setUpModule() -> None:
    global _orch_mod, _planner_mod, _explorer_mod, _code_mod, _gen_mod
    _ISOLATION_GUARD.snapshot()
    _ensure_open_webui_stubs()
    _orch_mod = _load_module_from_path(
        "ctx_agent_orchestration_tool",
        TOOLS_DIR / "agent_orchestration_tool.py",
    )
    _planner_mod = _load_module_from_path(
        "ctx_strategic_planner", TOOLS_DIR / "strategic_planner.py"
    )
    _explorer_mod = _load_module_from_path(
        "ctx_file_content_explorer", TOOLS_DIR / "file_content_explorer.py"
    )
    _code_mod = _load_module_from_path(
        "ctx_code_executor_tool", TOOLS_DIR / "code_executor_tool.py"
    )
    _gen_mod = _load_module_from_path(
        "ctx_generalist_tools", TOOLS_DIR / "generalist_tools.py"
    )


def tearDownModule() -> None:
    global _orch_mod, _planner_mod, _explorer_mod, _code_mod, _gen_mod
    _orch_mod = None
    _planner_mod = None
    _explorer_mod = None
    _code_mod = None
    _gen_mod = None
    _ISOLATION_GUARD.restore()


def _run(coro):
    return asyncio.run(coro)


class _SandboxTempMixin:
    """Isole ECHO_USERS_ROOT et ECHO_BASE_DATA_DIR en dossier temporaire."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root_dir = self._tmpdir.name
        self.users_root = os.path.join(self.root_dir, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self._patches = []

        import echo_codex_git
        import echo_constants
        import echo_paths
        import echo_state_manager
        import echo_window_manager

        for mod in (
            echo_constants,
            echo_paths,
            echo_codex_git,
            echo_state_manager,
            echo_window_manager,
            _gen_mod,
        ):
            if hasattr(mod, "ECHO_USERS_ROOT"):
                p = mock.patch.object(mod, "ECHO_USERS_ROOT", self.users_root)
                p.start()
                self._patches.append(p)
            if hasattr(mod, "ECHO_BASE_DATA_DIR"):
                p = mock.patch.object(
                    mod, "ECHO_BASE_DATA_DIR", self.root_dir
                )
                p.start()
                self._patches.append(p)

        import echo_db_schema

        echo_db_schema.ensure_db(
            echo_paths.get_echo_identity_db_path("u1"), kind="identity"
        )
        echo_db_schema.ensure_db(
            echo_paths.get_echo_session_db_path("u1", "c1"), kind="session"
        )

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmpdir.cleanup()


class TestContextualToolsIntegration(_SandboxTempMixin, unittest.TestCase):
    """Vérifie les 6 groupes d'appels contextuels (valides et invalides)."""

    def test_01_manage_skills_contextual(self) -> None:
        import echo_constants
        import echo_core
        import echo_events
        import echo_gemini_client

        tools = _orch_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1"}

        res_forge = _run(
            tools.manage_skills(
                action="forge",
                skill_id="sec_auditor",
                name="Auditeur Sécurité",
                description="Audit applicatif et durcissement.",
                instructions="Vérifier les surfaces d'attaque.",
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(res_forge["status"]["status"], "success")

        res_list = _run(
            tools.manage_skills(
                action="list", __user__=user, __metadata__=meta
            )
        )
        self.assertEqual(res_list["status"]["status"], "success")
        self.assertIn("sec_auditor", res_list["text"])

        res_read = _run(
            tools.manage_skills(
                action="read",
                skill_id="sec_auditor",
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(res_read["status"]["status"], "success")
        self.assertIn("Auditeur Sécurité", res_read["text"])

        fake_search_resp = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {"best_matches": ["sec_auditor"]}
                                )
                            }
                        ]
                    }
                }
            ]
        }
        with mock.patch.object(
            echo_gemini_client.EchoGeminiClient,
            "call_cascade",
            new=mock.AsyncMock(
                return_value=(fake_search_resp, "MODEL_APOLLO", "ok")
            ),
        ):
            res_search = _run(
                tools.manage_skills(
                    action="search",
                    need_description="Audit sécurité",
                    __user__=user,
                    __metadata__=meta,
                )
            )
        self.assertEqual(res_search["status"]["status"], "success")
        self.assertIn("sec_auditor", res_search["text"])

        self.assertEqual(
            _run(
                tools.manage_skills(
                    action="read", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                tools.manage_skills(
                    action="search", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                tools.manage_skills(
                    action="forge",
                    skill_id="s2",
                    name="N",
                    description="D",
                    __user__=user,
                    __metadata__=meta,
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                tools.manage_skills(
                    action="delete", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )

        tok_sub = echo_constants.ECHO_SUBAGENT_CONTEXT.set(
            {"is_subagent": True, "sub_sid": "sub_1"}
        )
        try:
            res_hd = _run(
                tools.manage_skills(
                    action="delete",
                    skill_id="sec_auditor",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(
                res_hd["status"]["error_code"], "headless_forbidden"
            )
        finally:
            echo_constants.ECHO_SUBAGENT_CONTEXT.reset(tok_sub)

        partner_ctx = {
            "role": "echo_partner",
            "channel_id": "c1",
            "echo_number": 1,
        }
        with mock.patch.object(
            echo_core,
            "resolve_active_channel_context",
            return_value=partner_ctx,
        ):
            res_p_forge = _run(
                tools.manage_skills(
                    action="forge",
                    skill_id="s3",
                    name="N",
                    description="D",
                    instructions="I",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(
                res_p_forge["status"]["error_code"], "channel_forbidden"
            )
            res_p_del = _run(
                tools.manage_skills(
                    action="delete",
                    skill_id="sec_auditor",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(
                res_p_del["status"]["error_code"], "channel_forbidden"
            )

        with mock.patch.object(
            echo_events.EchoEvents,
            "confirm",
            new=mock.AsyncMock(return_value=True),
        ):
            res_del = _run(
                tools.manage_skills(
                    action="delete",
                    skill_id="sec_auditor",
                    __user__=user,
                    __metadata__=meta,
                )
            )
        self.assertEqual(res_del["status"]["status"], "success")

    def test_02_consult_and_manage_plan_contextual(self) -> None:
        import echo_constants
        import echo_gemini_client

        self.assertIn("manage_plan", echo_constants.DELEGATE_AGENT_BLACKLIST)
        self.assertNotIn(
            "consult_plan", echo_constants.DELEGATE_AGENT_BLACKLIST
        )

        planner = _planner_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1"}
        fake_tools = {
            "manage_sandbox": {"spec": {"description": "Exécute un script."}}
        }

        build_md = (
            "=== PLAN ===\n"
            "---\n"
            "plan_id: placeholder\n"
            "status: proposed\n"
            "---\n"
            "# Plan Test\n"
            "## Phase 1\n"
            "=== TASKS ===\n"
            "- [ ] 1. Initialiser\n"
            "  - [ ] 1.1 Vérifier\n"
        )
        fake_build = {
            "candidates": [
                {
                    "content": {"parts": [{"text": build_md}]},
                    "finishReason": "STOP",
                }
            ]
        }

        with mock.patch.object(
            echo_gemini_client.EchoGeminiClient,
            "call_cascade",
            new=mock.AsyncMock(
                return_value=(fake_build, "MODEL_PROMETHEUS", "ok")
            ),
        ):
            res_build = _run(
                planner.manage_plan(
                    action="build",
                    goal="Déployer module test",
                    context="Environnement local",
                    __user__=user,
                    __metadata__=meta,
                    __tools__=fake_tools,
                )
            )
        self.assertEqual(res_build["status"]["status"], "success")
        plan_id = res_build["status"]["plan_id"]

        res_read = _run(
            planner.consult_plan(
                action="read",
                plan_id=plan_id,
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(res_read["status"]["status"], "success")
        self.assertIn("# Plan Test", res_read["text"])

        upd_md = (
            "---\n"
            f"plan_id: {plan_id}\n"
            "status: proposed\n"
            "---\n"
            "# Plan Test Révisé\n"
        )
        fake_upd = {
            "candidates": [
                {
                    "content": {"parts": [{"text": upd_md}]},
                    "finishReason": "STOP",
                }
            ]
        }
        with mock.patch.object(
            echo_gemini_client.EchoGeminiClient,
            "call_cascade",
            new=mock.AsyncMock(
                return_value=(fake_upd, "MODEL_APOLLO", None)
            ),
        ):
            res_upd = _run(
                planner.manage_plan(
                    action="update",
                    plan_id=plan_id,
                    instructions="Ajouter phase 2",
                    __user__=user,
                    __metadata__=meta,
                )
            )
        self.assertEqual(res_upd["status"]["status"], "success")

        fake_analyze = {
            "candidates": [
                {
                    "content": {"parts": [{"text": "Audit OK."}]},
                    "finishReason": "STOP",
                }
            ]
        }
        with mock.patch.object(
            echo_gemini_client.EchoGeminiClient,
            "call_cascade",
            new=mock.AsyncMock(
                return_value=(fake_analyze, "MODEL_PROMETHEUS", "ok")
            ),
        ):
            res_ana = _run(
                planner.consult_plan(
                    action="analyze",
                    plan_id=plan_id,
                    __user__=user,
                    __metadata__=meta,
                )
            )
        self.assertEqual(res_ana["status"]["status"], "success")

        res_proc = _run(
            planner.manage_plan(
                action="process",
                plan_id=plan_id,
                user_already_validated=True,
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(res_proc["status"]["status"], "success")
        self.assertEqual(res_proc["status"]["plan_status"], "executing")

        res_empty_sum = _run(
            planner.manage_plan(
                action="close",
                plan_id=plan_id,
                final_status="success",
                execution_summary="",
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(
            res_empty_sum["status"]["error_code"], "empty_summary"
        )

        res_close = _run(
            planner.manage_plan(
                action="close",
                plan_id=plan_id,
                final_status="success",
                execution_summary="Terminé avec succès.",
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(res_close["status"]["status"], "success")

        res_del = _run(
            planner.manage_plan(
                action="delete",
                plan_id=plan_id,
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(res_del["status"]["status"], "success")

        self.assertEqual(
            _run(
                planner.manage_plan(
                    action="build", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                planner.manage_plan(
                    action="update",
                    plan_id=plan_id,
                    __user__=user,
                    __metadata__=meta,
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                planner.manage_plan(
                    action="process", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                planner.manage_plan(
                    action="close",
                    plan_id=plan_id,
                    execution_summary="x",
                    __user__=user,
                    __metadata__=meta,
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                planner.manage_plan(
                    action="delete", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                planner.consult_plan(
                    action="read",
                    plan_id="plan_inexistant",
                    __user__=user,
                    __metadata__=meta,
                )
            )["status"]["error_code"],
            "plan_not_found",
        )

    def test_03_consult_multimedia_file_contextual(self) -> None:
        import echo_core
        import echo_prompts

        explorer = _explorer_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1"}

        mock_exec = mock.AsyncMock(
            return_value={"text": "OK", "status": {"status": "success"}}
        )
        with mock.patch.object(
            explorer, "_execute_multimodal_analysis", new=mock_exec
        ):
            r_probe = _run(
                explorer.consult_multimedia_file(
                    file_id="f1.mp4",
                    query="Quelle couleur ?",
                    start_time="00:01",
                    end_time="00:05",
                    fps=2.0,
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_probe["status"]["status"], "success")
            self.assertEqual(mock_exec.call_args.kwargs["mode"], "probe")
            self.assertEqual(
                mock_exec.call_args.kwargs["user_prompt"], "Quelle couleur ?"
            )
            self.assertEqual(mock_exec.call_args.kwargs["start_time"], "00:01")
            self.assertEqual(mock_exec.call_args.kwargs["end_time"], "00:05")
            self.assertEqual(mock_exec.call_args.kwargs["fps"], 2.0)

            r_inst = _run(
                explorer.consult_multimedia_file(
                    file_id="f1.pdf",
                    instruction="Décris tout",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_inst["status"]["status"], "success")
            self.assertEqual(mock_exec.call_args.kwargs["mode"], "sensory")
            self.assertEqual(
                mock_exec.call_args.kwargs["user_prompt"], "Décris tout"
            )

            r_def = _run(
                explorer.consult_multimedia_file(
                    file_id="f1.png", __user__=user, __metadata__=meta
                )
            )
            self.assertEqual(r_def["status"]["status"], "success")
            self.assertEqual(mock_exec.call_args.kwargs["mode"], "sensory")
            self.assertEqual(
                mock_exec.call_args.kwargs["user_prompt"],
                echo_prompts.USR_EXPLORE_SENSORY,
            )

        r_both = _run(
            explorer.consult_multimedia_file(
                file_id="f1.png",
                query="Q",
                instruction="I",
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(r_both["status"]["error_code"], "invalid_arguments")

        r_missing = _run(
            explorer.consult_multimedia_file(
                file_id="introuvable.png",
                query="Q",
                __user__=user,
                __metadata__=meta,
            )
        )
        self.assertEqual(r_missing["status"]["status"], "error")
        self.assertEqual(r_missing["status"]["error_code"], "file_not_found")

        partner_ctx = {
            "role": "echo_partner",
            "channel_id": "c1",
            "echo_number": 1,
        }
        with mock.patch.object(
            echo_core,
            "resolve_active_channel_context",
            return_value=partner_ctx,
        ):
            r_blocked = _run(
                explorer.consult_multimedia_file(
                    file_id="f1.png", __user__=user, __metadata__=meta
                )
            )
            self.assertEqual(
                r_blocked["status"]["error_code"], "channel_forbidden"
            )

    def test_04_manage_sandbox_contextual(self) -> None:
        import echo_constants
        import echo_paths
        import echo_window_manager

        sb_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "sandbox"
        )
        os.makedirs(sb_dir, exist_ok=True)
        script_path = os.path.join(sb_dir, "hello.py")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write("print('hello')\n")

        code_tools = _code_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1"}

        class _Resp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        async def _fake_post(url, json=None, timeout=None):
            if url.endswith("/kill"):
                return _Resp(
                    200,
                    {"status": "killed", "run_ids": ["run_1"], "pids": [42]},
                )
            return _Resp(
                200,
                {
                    "status": "success",
                    "output": "hello\n",
                    "exit_code": 0,
                    "duration": 0.1,
                },
            )

        async def _fake_get(url, params=None, timeout=None):
            rid = (params or {}).get("run_id")
            if rid == "missing_run":
                return _Resp(200, {"status": "not_found"})
            if not rid:
                return _Resp(
                    200,
                    {
                        "jobs": [
                            {
                                "run_id": "run_1",
                                "file_path": "hello.py",
                                "state": "running",
                                "pid": 42,
                                "elapsed_sec": 1.0,
                            }
                        ]
                    },
                )
            return _Resp(
                200,
                {
                    "status": "ok",
                    "state": "running",
                    "file_path": "hello.py",
                    "pid": 42,
                    "elapsed_sec": 1.1,
                    "stdout_chunk": "tick\n",
                    "stderr_chunk": "",
                    "stdout_offset": 5,
                    "stderr_offset": 0,
                },
            )

        fake_client = types.SimpleNamespace(post=_fake_post, get=_fake_get)
        with mock.patch.object(
            _code_mod, "get_internal_http_client", return_value=fake_client
        ):
            r_run = _run(
                code_tools.manage_sandbox(
                    action="run",
                    file_path="hello.py",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_run["status"]["status"], "success")

            r_stat_list = _run(
                code_tools.manage_sandbox(
                    action="status", __user__=user, __metadata__=meta
                )
            )
            self.assertEqual(r_stat_list["status"]["status"], "success")
            self.assertEqual(len(r_stat_list["status"]["jobs"]), 1)

            r_stat_one = _run(
                code_tools.manage_sandbox(
                    action="status",
                    run_id="run_1",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_stat_one["status"]["status"], "success")

            r_listen = _run(
                code_tools.manage_sandbox(
                    action="listen",
                    run_id="run_1",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_listen["status"]["status"], "success")

            r_kill = _run(
                code_tools.manage_sandbox(
                    action="kill",
                    run_id="run_1",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_kill["status"]["status"], "killed")

            r_not_found = _run(
                code_tools.manage_sandbox(
                    action="status",
                    run_id="missing_run",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_not_found["status"]["error_code"], "not_found")

        self.assertEqual(
            _run(
                code_tools.manage_sandbox(
                    action="run", __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                code_tools.manage_sandbox(
                    action="status", __user__=user, __metadata__={}
                )
            )["status"]["error_code"],
            "missing_context",
        )

        wm = echo_window_manager.get_window_manager()
        wm.set_sandbox_run_owner("u1", "c1", "run_other", "other_sub")
        tok_sub = echo_constants.ECHO_SUBAGENT_CONTEXT.set(
            {"is_subagent": True, "sub_sid": "my_sub"}
        )
        try:
            r_denied = _run(
                code_tools.manage_sandbox(
                    action="status",
                    run_id="run_other",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_denied["status"]["error_code"], "access_denied")
        finally:
            echo_constants.ECHO_SUBAGENT_CONTEXT.reset(tok_sub)
            wm.pop_sandbox_run_owner("u1", "c1", "run_other")

    def test_05_call_api_and_list_other_chats_ids(self) -> None:
        import echo_paths
        from echo_state_manager import EchoStateManager

        gen = _gen_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1"}

        for bad_url in (
            "http://127.0.0.1:8080/test",
            "http://echo-qdrant:6333",
        ):
            r_ssrf = _run(
                gen.call_api(url=bad_url, __user__=user, __metadata__=meta)
            )
            self.assertEqual(r_ssrf["status"]["error_code"], "ssrf_blocked")

        class _FakeResp:
            def __init__(self, code: int, body: dict):
                self.status_code = code
                self._body = body
                self.text = json.dumps(body)

            def json(self):
                return self._body

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def request(self, method, url, headers=None, json=None):
                if "notfound" in url:
                    return _FakeResp(404, {"error": "nope"})
                return _FakeResp(200, {"method": method, "ok": True})

        with (
            mock.patch.object(
                gen, "_is_safe_url", new=mock.AsyncMock(return_value=True)
            ),
            mock.patch.object(
                _gen_mod.httpx, "AsyncClient", new=_FakeAsyncClient
            ),
        ):
            r_get = _run(
                gen.call_api(
                    url="https://api.example.com/v1/data",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_get["status"]["status"], "success")
            self.assertEqual(r_get["status"]["http_status"], 200)

            r_post = _run(
                gen.call_api(
                    url="https://api.example.com/v1/data",
                    method="POST",
                    headers={"X-Test": "1"},
                    body={"k": "v"},
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_post["status"]["status"], "success")

            r_404 = _run(
                gen.call_api(
                    url="https://api.example.com/notfound",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_404["status"]["error_code"], "http_404")

        self.assertEqual(
            _run(
                gen.list_other_chats_ids(__user__=user, __metadata__={})
            )["status"]["error_code"],
            "missing_context",
        )

        r_empty = _run(
            gen.list_other_chats_ids(__user__=user, __metadata__=meta)
        )
        self.assertEqual(r_empty["status"]["status"], "success")
        self.assertEqual(r_empty["status"]["count"], 0)

        other_main = os.path.join(
            echo_paths.get_echo_session_path("u1", "c2", "codex"), "main"
        )
        os.makedirs(other_main, exist_ok=True)
        with open(
            os.path.join(other_main, "app.py"), "w", encoding="utf-8"
        ) as fh:
            fh.write("x = 1\n")

        r_found = _run(
            gen.list_other_chats_ids(__user__=user, __metadata__=meta)
        )
        self.assertEqual(r_found["status"]["status"], "success")
        self.assertGreaterEqual(r_found["status"]["count"], 1)

        sm = EchoStateManager(user_id="u1", chat_id="c1")
        self.assertTrue(sm.has_pending_directive("codex_urn_directive"))

    def test_06_activate_tool_packs_and_tool_advisor_cycle(self) -> None:
        import echo_constants
        import echo_core
        import echo_gemini_client
        import echo_subagent_hub
        from echo_state_manager import EchoStateManager

        gen = _gen_mod.Tools()
        n8n_mod = _load_module_from_path(
            "ctx_n8n_orchestrator_tool",
            TOOLS_DIR / "n8n_orchestrator_tool.py",
        )
        n8n_tools = n8n_mod.Tools()

        user = {"id": "u1"}
        meta = {"chat_id": "c1"}

        self.assertEqual(
            _run(
                gen.activate_tool_packs(
                    pack_ids=[], __user__=user, __metadata__=meta
                )
            )["status"]["error_code"],
            "invalid_arguments",
        )
        self.assertEqual(
            _run(
                gen.activate_tool_packs(
                    pack_ids=["n8n"], __user__=user, __metadata__={}
                )
            )["status"]["error_code"],
            "missing_context",
        )

        tools_dict = {
            "activate_tool_packs": {
                "callable": gen.activate_tool_packs,
                "spec": {
                    "name": "activate_tool_packs",
                    "description": "Active un pack.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            "tool_advisor": {
                "callable": gen.tool_advisor,
                "spec": {
                    "name": "tool_advisor",
                    "description": "Conseiller.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            "manage_n8n_workflow": {
                "callable": n8n_tools.manage_n8n_workflow,
                "spec": {
                    "name": "manage_n8n_workflow",
                    "description": "Cycle N8N.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        }
        raw_specs = [
            {"type": "function", "function": entry["spec"]}
            for entry in tools_dict.values()
        ]

        with mock.patch.object(
            echo_subagent_hub, "get_chat_tools", return_value=tools_dict
        ):
            r_inv = _run(
                gen.activate_tool_packs(
                    pack_ids=["inexistant", "generalist"],
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_inv["status"]["error_code"], "invalid_pack_id")

            r_act = _run(
                gen.activate_tool_packs(
                    pack_ids=["n8n"], __user__=user, __metadata__=meta
                )
            )
            self.assertEqual(r_act["status"]["status"], "success")
            self.assertIn("n8n", r_act["status"]["newly_activated"])
            self.assertIn("manage_n8n_workflow", r_act["text"])
            self.assertIn("cycle N8N", r_act["text"])

        saved_active = echo_core.parse_active_tool_packs(
            EchoStateManager(user_id="u1", chat_id="c1").get_session_setting(
                echo_constants.ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY
            )
        )
        self.assertEqual(saved_active, ["n8n"])

        filtered = echo_core.filter_tools_by_active_packs(
            raw_specs, tools_dict, saved_active
        )
        gem_tools = echo_core.convert_owui_tools(
            filtered,
            model_policy="AUTO:MODEL_ATHENA",
            tools_dict=tools_dict,
            active_packs=saved_active,
        )
        decl_names = [
            d["name"] for d in gem_tools[0]["functionDeclarations"]
        ]
        self.assertIn("manage_n8n_workflow", decl_names)

        r_no_user = _run(
            gen.tool_advisor(objective="Test", __user__={}, __metadata__=meta)
        )
        self.assertEqual(r_no_user["status"]["error_code"], "missing_context")

        captured_prompts = []

        async def _fake_advisor_llm(
            target_model_key, payload, *args, **kwargs
        ):
            sys_txt = payload["systemInstruction"]["parts"][0]["text"]
            captured_prompts.append(sys_txt)
            return (
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "Prescription opérationnelle."}
                                ]
                            }
                        }
                    ]
                },
                "MODEL_APOLLO",
                "ok",
            )

        EchoStateManager(user_id="u1", chat_id="c1").save_session_setting(
            echo_constants.ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY, json.dumps([])
        )
        with (
            mock.patch.object(
                echo_subagent_hub, "get_chat_tools", return_value=tools_dict
            ),
            mock.patch.object(
                echo_gemini_client.EchoGeminiClient,
                "call_cascade",
                new=_fake_advisor_llm,
            ),
        ):
            r_adv_main = _run(
                gen.tool_advisor(
                    objective="Déployer un workflow n8n en daemon",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_adv_main["status"]["status"], "success")
            self.assertEqual(
                r_adv_main["status"]["recommended_packs"], ["n8n"]
            )
            self.assertIn("💡 Packs recommandés à activer", r_adv_main["text"])
            self.assertIn("[INACTIF", captured_prompts[-1])

            r_adv_targets = _run(
                gen.tool_advisor(
                    objective="Diagnostiquer erreur N8N",
                    target_tools="manage_n8n_workflow",
                    error_context="timeout daemon",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(r_adv_targets["status"]["status"], "success")
            self.assertEqual(
                r_adv_targets["status"]["recommended_packs"], ["n8n"]
            )

            tok_sub = echo_constants.ECHO_SUBAGENT_CONTEXT.set(
                {
                    "is_subagent": True,
                    "sub_sid": "sub_leaf",
                    "can_delegate": False,
                    "group_id": "grp_1",
                    "depth": 1,
                }
            )
            try:
                r_adv_sub = _run(
                    gen.tool_advisor(
                        objective="Déployer un workflow n8n en daemon",
                        __user__=user,
                        __metadata__=meta,
                    )
                )
                self.assertEqual(r_adv_sub["status"]["status"], "success")
                self.assertNotIn("recommended_packs", r_adv_sub["status"])
                sub_prompt = captured_prompts[-1]
                caller_blk = sub_prompt.rsplit("<caller_context>", 1)[1].split(
                    "</caller_context>", 1
                )[0]
                sigs_blk = sub_prompt.rsplit(
                    "<available_tools_signatures>", 1
                )[1].split("</available_tools_signatures>", 1)[0]
                self.assertNotIn("[INACTIF", caller_blk)
                self.assertNotIn("[INACTIF", sigs_blk)
                self.assertNotIn("activate_tool_packs", sigs_blk)
                self.assertIn(
                    "Suggestion et appel de `activate_tool_packs` "
                    "ABSOLUMENT INTERDITS",
                    caller_blk,
                )
            finally:
                echo_constants.ECHO_SUBAGENT_CONTEXT.reset(tok_sub)


if __name__ == "__main__":
    unittest.main()
