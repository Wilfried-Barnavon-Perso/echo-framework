# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests de non-régression — Injection d'images en contexte, repli TZ, réhydratation et Canaux ECHO."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
PIPES_DIR = REPO_ROOT / "10-owui-pipes"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
ECHO_UI_BACKEND = REPO_ROOT / "16-docker-echo-webui" / "backend"
TESTS_DIR = Path(__file__).resolve().parent

for _p in (str(LIBS_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_aec  # noqa: E402
import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()

# PNG 1x1 valide encodé en base64 (< 1 Mo)
_PNG_1X1_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
_PNG_1X1_BYTES = base64.b64decode(_PNG_1X1_B64)


import echo_i18n  # noqa: E402
import echo_ingestion  # noqa: E402


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_module(mod_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_fake_open_webui_and_sqlalchemy() -> dict[str, types.ModuleType]:
    """Construit des stubs isolés pour open_webui.* et sqlalchemy.* hors conteneur Docker."""
    mod_root = types.ModuleType("open_webui")
    mod_root.__path__ = []
    mod_internal = types.ModuleType("open_webui.internal")
    mod_internal.__path__ = []
    mod_internal_db = types.ModuleType("open_webui.internal.db")
    mod_internal_db.get_async_db_context = lambda *a, **kw: None

    mod_models = types.ModuleType("open_webui.models")
    mod_models.__path__ = []

    mod_chats = types.ModuleType("open_webui.models.chats")

    class _DummyChats:
        @staticmethod
        async def get_chat_by_id_and_user_id(*args: Any, **kwargs: Any) -> Any:
            return None

        @staticmethod
        async def get_chat_list_by_user_id_and_tag_name(*args: Any, **kwargs: Any) -> list[Any]:
            return []

        @staticmethod
        async def get_message_by_id_and_message_id(*args: Any, **kwargs: Any) -> Any:
            return None

    mod_chats.Chats = _DummyChats
    mod_chats.Chat = object
    mod_chats.ChatForm = object
    mod_chats.ChatModel = object
    mod_chats.is_channel_chat = lambda *a, **kw: True

    mod_chat_msgs = types.ModuleType("open_webui.models.chat_messages")
    mod_chat_msgs.ChatMessages = object

    mod_access = types.ModuleType("open_webui.models.access_grants")
    mod_access.AccessGrants = object

    mod_users = types.ModuleType("open_webui.models.users")
    mod_users.User = object
    mod_users.Users = object

    mod_tags = types.ModuleType("open_webui.models.tags")
    mod_tags.Tags = object

    mod_tasks = types.ModuleType("open_webui.tasks")
    mod_tasks.stop_item_tasks = lambda *a, **kw: None

    mod_utils = types.ModuleType("open_webui.utils")
    mod_utils.__path__ = []
    mod_channels = types.ModuleType("open_webui.utils.channels")
    mod_channels.extract_mentions = lambda content: []
    mod_channels.replace_mentions = lambda content: content
    mod_auth = types.ModuleType("open_webui.utils.auth")
    mod_auth.get_verified_user = lambda: None

    mod_echo = types.ModuleType("open_webui.echo")
    mod_echo.__path__ = []
    mod_runtime = types.ModuleType("open_webui.echo.runtime")
    mod_runtime.ensure_echo_sys_path = lambda: None
    mod_http_utils = types.ModuleType("open_webui.echo.http_utils")
    mod_http_utils.resolve_api_lang = lambda *a, **kw: "fr"

    sa_mod = types.ModuleType("sqlalchemy")
    sa_mod.select = lambda *a, **kw: None
    sa_orm = types.ModuleType("sqlalchemy.orm")
    sa_orm_attrs = types.ModuleType("sqlalchemy.orm.attributes")
    sa_orm_attrs.flag_modified = lambda *a, **kw: None

    return {
        "open_webui": mod_root,
        "open_webui.internal": mod_internal,
        "open_webui.internal.db": mod_internal_db,
        "open_webui.models": mod_models,
        "open_webui.models.chats": mod_chats,
        "open_webui.models.chat_messages": mod_chat_msgs,
        "open_webui.models.access_grants": mod_access,
        "open_webui.models.users": mod_users,
        "open_webui.models.tags": mod_tags,
        "open_webui.tasks": mod_tasks,
        "open_webui.utils": mod_utils,
        "open_webui.utils.channels": mod_channels,
        "open_webui.utils.auth": mod_auth,
        "open_webui.echo": mod_echo,
        "open_webui.echo.runtime": mod_runtime,
        "open_webui.echo.http_utils": mod_http_utils,
        "sqlalchemy": sa_mod,
        "sqlalchemy.orm": sa_orm,
        "sqlalchemy.orm.attributes": sa_orm_attrs,
    }


class TestImageContextInjection(unittest.IsolatedAsyncioTestCase):
    """Vérifie le pipeline d'injection d'images, le repli TZ et la propagation Canal."""

    def _enter_isolated_users_root(self) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        users_root = os.path.join(tmp.name, "users")
        os.makedirs(users_root, exist_ok=True)
        for p in (
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
        ):
            p.start()
            self.addCleanup(p.stop)
        return users_root

    def _load_filter_with_stubs(self) -> Any:
        stubs = _make_fake_open_webui_and_sqlalchemy()
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        return _load_module(
            "echo_test_ncf_img_ctx",
            FILTERS_DIR / "new_context_filter.py",
        )

    async def test_inlet_injects_image_inline_data_when_current_datetime_is_valid(self) -> None:
        self._enter_isolated_users_root()
        ncf_mod = self._load_filter_with_stubs()

        user_id = "u_img_valid_dt"
        chat_id = "c_img_valid_dt"
        fid = "img-png-1"
        global_files_dir = echo_paths.get_echo_global_path(user_id, "files")
        os.makedirs(global_files_dir, exist_ok=True)
        upload_path = os.path.join(global_files_dir, f"{fid}_photo.png")
        with open(upload_path, "wb") as fh:
            fh.write(_PNG_1X1_BYTES)

        pipeline_res = {
            "status": "success",
            "type": echo_constants.FILE_INGESTION_STATUS["PUT_IN_CONTEXT"],
            "fid": fid,
            "name": "photo.png",
            "mime": "image/png",
            "sub_type": "binary",
            "storage_path": upload_path,
            "content": {
                "anchor": "📎 **Fichier joint : photo.png** (image/png)",
                "mime": "image/png",
                "data": _PNG_1X1_B64,
            },
        }

        fake_ingestion_mod = types.ModuleType("echo_ingestion")

        class _FakeIngestionPipeline:
            def __init__(self, valves: Any = None) -> None:
                self.valves = valves

            async def process_file_task(
                self, uid: str, f_obj: dict, cid: str, events: Any, lang: str = "fr"
            ) -> dict:
                return dict(pipeline_res)

        fake_ingestion_mod.EchoIngestionPipeline = _FakeIngestionPipeline

        with (
            mock.patch.dict(sys.modules, {"echo_ingestion": fake_ingestion_mod}),
            mock.patch.object(ncf_mod, "wait_for_chat_clone", new=mock.AsyncMock(return_value=None)),
            mock.patch.object(
                ncf_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=[]),
            ),
        ):
            flt = ncf_mod.Filter()
            body = {
                "messages": [{"role": "user", "id": "m1", "content": "Décris cette image"}],
                "files": [
                    {"id": fid, "name": "photo.png", "content_type": "image/png", "type": "image"}
                ],
                "metadata": {"chat_id": chat_id},
            }
            meta = {
                "chat_id": chat_id,
                "user_message_id": "m1",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-08 12:00:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            }
            res = await flt.inlet(body, __user__={"id": user_id, "name": "Alice"}, __metadata__=meta)

        draft = res["metadata"].get("_echo_user_parts_draft")
        self.assertIsInstance(draft, list)
        inline_parts = [p for p in draft if isinstance(p, dict) and "inline_data" in p]
        self.assertEqual(len(inline_parts), 1)
        self.assertEqual(
            inline_parts[0]["inline_data"],
            {"mime_type": "image/png", "data": _PNG_1X1_B64},
        )
        self.assertEqual(len(res["metadata"].get("_echo_files_to_seal") or []), 1)

        draft_text = "\n".join(p.get("text", "") for p in draft if isinstance(p, dict) and "text" in p)
        self.assertIn('<artifact id="AEC_evenement_systeme"', draft_text)
        self.assertIn("photo.png", draft_text)
        self.assertIn("image/png", draft_text)

    async def test_inlet_delta_resources_with_valid_current_datetime_and_invalid_tz_fallback(self) -> None:
        self._enter_isolated_users_root()
        ncf_mod = self._load_filter_with_stubs()

        user_id = "u_delta_tz"
        chat_id = "c_delta_tz"
        delta_rows = [
            {
                "id": "res-delta-none",
                "name": "delta_none.png",
                "mime": "image/png",
                "resource_type": "generated",
                "status": "ready",
                "created_at": None,
                "summary": "Image générée sans timestamp",
            },
            {
                "id": "res-delta-ts",
                "name": "delta_ts.png",
                "mime": "image/png",
                "resource_type": "generated",
                "status": "ready",
                "created_at": 1700000000,
                "summary": "Image générée avec timestamp",
            },
        ]

        orig_get_resources = echo_state_manager.EchoStateManager.get_resources

        def _fake_get_resources(self_sm: Any, *args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
            if kwargs.get("created_after") is not None:
                return list(delta_rows)
            if kwargs.get("status"):
                return []
            return orig_get_resources(self_sm, *args, **kwargs)

        with (
            mock.patch.object(ncf_mod, "wait_for_chat_clone", new=mock.AsyncMock(return_value=None)),
            mock.patch.object(
                ncf_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=[]),
            ),
            mock.patch.object(
                echo_state_manager.EchoStateManager,
                "get_resources",
                autospec=True,
                side_effect=_fake_get_resources,
            ),
        ):
            flt = ncf_mod.Filter()
            body = {
                "messages": [{"role": "user", "id": "m1", "content": "Vérifie les événements"}],
                "metadata": {"chat_id": chat_id, "_echo_last_event_check_at": 1000},
            }
            meta = {
                "chat_id": chat_id,
                "user_message_id": "m1",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-08 12:00:00",
                    "{{CURRENT_TIMEZONE}}": "Invalid/Zone",
                },
            }
            with mock.patch.object(
                echo_aec.EchoAEC,
                "render_system_events",
                wraps=echo_aec.EchoAEC.render_system_events,
            ) as spy_render:
                res = await flt.inlet(body, __user__={"id": user_id, "name": "Bob"}, __metadata__=meta)
                captured_call = spy_render.call_args

            body_no_dt = {
                "messages": [{"role": "user", "id": "m2", "content": "Vérifie fallback TZ"}],
                "metadata": {"chat_id": chat_id, "_echo_last_event_check_at": 1000},
            }
            meta_no_dt = {
                "chat_id": chat_id,
                "user_message_id": "m2",
                "variables": {
                    "{{CURRENT_TIMEZONE}}": "Invalid/Zone",
                },
            }
            res_no_dt = await flt.inlet(
                body_no_dt, __user__={"id": user_id, "name": "Bob"}, __metadata__=meta_no_dt
            )

        self.assertIsNotNone(captured_call)
        captured_events = (
            captured_call.kwargs["sys_events"]
            if "sys_events" in captured_call.kwargs
            else captured_call.args[0]
        )
        events_by_name = {evt.get("name"): evt for evt in captured_events}
        self.assertIn("delta_ts.png", events_by_name)
        self.assertIn("delta_none.png", events_by_name)
        self.assertEqual(events_by_name["delta_ts.png"].get("date"), "2023-11-14 22:13:20")
        self.assertRegex(
            str(events_by_name["delta_none.png"].get("date") or ""),
            r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}",
        )

        self.assertEqual(res["metadata"]["_echo_env_info"]["date_et_heure"], "2026-12-08 12:00:00")
        draft = res["metadata"].get("_echo_user_parts_draft")
        self.assertIsInstance(draft, list)
        draft_text = "\n".join(p.get("text", "") for p in draft if isinstance(p, dict) and "text" in p)
        self.assertIn('<artifact id="AEC_evenement_systeme"', draft_text)
        self.assertIn("Image générée avec timestamp", draft_text)
        self.assertIn("Image générée sans timestamp", draft_text)
        self.assertLess(
            draft_text.index("Image générée avec timestamp"),
            draft_text.index("Image générée sans timestamp"),
        )
        self.assertEqual(res_no_dt["metadata"]["_echo_env_info"]["timezone"], "UTC")

    async def test_inlet_rehydrates_already_processed_resources_with_name_and_mime(self) -> None:
        self._enter_isolated_users_root()
        ncf_mod = self._load_filter_with_stubs()

        user_id = "u_rehydrate"
        chat_id = "c_rehydrate"
        vault_dir = echo_paths.get_echo_session_path(user_id, chat_id, "files")
        os.makedirs(vault_dir, exist_ok=True)

        media_path = os.path.join(vault_dir, "fid-media_diagram.png")
        with open(media_path, "wb") as fh:
            fh.write(_PNG_1X1_BYTES)

        codex_path = os.path.join(vault_dir, "fid-codex_notes.py")
        with open(codex_path, "w", encoding="utf-8") as fh:
            fh.write("print('echo')\n")

        summary_path = os.path.join(vault_dir, "fid-summary_report.pdf")
        with open(summary_path, "wb") as fh:
            fh.write(b"%PDF-1.4\n")

        sm = echo_state_manager.EchoStateManager(user_id=user_id, chat_id=chat_id)
        sm.save_resource(
            id="fid-media",
            name="diagram.png",
            resource_type="media",
            status=echo_constants.FILE_INGESTION_STATUS["PUT_IN_CONTEXT"],
            mime="image/png",
            storage_path=media_path,
        )
        sm.save_resource(
            id="fid-codex",
            name="notes.py",
            resource_type="codex",
            status=echo_constants.FILE_INGESTION_STATUS["PUT_IN_CONTEXT"],
            mime="text/x-python",
            storage_path=codex_path,
        )
        sm.save_resource(
            id="fid-summary",
            name="report.pdf",
            resource_type="media",
            status=echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"],
            mime="application/pdf",
            summary='<artifact id="AEC_smart_context">Résumé du rapport</artifact>',
            storage_path=summary_path,
        )

        with (
            mock.patch.object(ncf_mod, "wait_for_chat_clone", new=mock.AsyncMock(return_value=None)),
            mock.patch.object(
                ncf_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=[]),
            ),
        ):
            flt = ncf_mod.Filter()
            body = {
                "messages": [{"role": "user", "id": "m2", "content": "Relis les fichiers"}],
                "files": [
                    {"id": "fid-media"},
                    {"id": "fid-codex"},
                    {"id": "fid-summary"},
                ],
                "metadata": {"chat_id": chat_id},
            }
            meta = {
                "chat_id": chat_id,
                "user_message_id": "m2",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-08 12:05:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            }
            res = await flt.inlet(body, __user__={"id": user_id, "name": "Claire"}, __metadata__=meta)

        draft = res["metadata"].get("_echo_user_parts_draft")
        self.assertIsInstance(draft, list)
        inline_parts = [p for p in draft if isinstance(p, dict) and "inline_data" in p]
        self.assertEqual(len(inline_parts), 1)
        self.assertEqual(
            inline_parts[0]["inline_data"],
            {"mime_type": "image/png", "data": _PNG_1X1_B64},
        )

        draft_text = "\n".join(p.get("text", "") for p in draft if isinstance(p, dict) and "text" in p)
        aec_blocks = re.findall(
            r'<artifact id="AEC_evenement_systeme"[^>]*>.*?</artifact>',
            draft_text,
            flags=re.DOTALL,
        )
        self.assertGreaterEqual(len(aec_blocks), 3)
        aec_block = "\n".join(aec_blocks)
        for expected in (
            "diagram.png",
            "image/png",
            "notes.py",
            "text/x-python",
            "report.pdf",
            "application/pdf",
        ):
            self.assertIn(expected, aec_block)
        self.assertNotIn("None", aec_block)

    async def test_orchestrator_preserves_multipart_image_on_cognitive_reminder(self) -> None:
        users_root = self._enter_isolated_users_root()
        stubs = _make_fake_open_webui_and_sqlalchemy()
        with mock.patch.dict(sys.modules, stubs):
            orch_mod = _load_module(
                "echo_test_orch_img_ctx",
                PIPES_DIR / "echo_orchestrator.py",
            )
            valves = types.SimpleNamespace(DEBUG_MODE=False)
            orch = orch_mod.Orchestrator(
                valves=valves,
                user_valves=types.SimpleNamespace(),
                data_dir=users_root,
                user_id="u_orch_img",
                chat_id="c_orch_img",
                model_origin="MODEL_APOLLO",
            )
            # Déclenche un palier AEC_REMINDERS (>= 8% de ECHO_MAX_CONTEXT_SIZE = 83886)
            orch.user_data_manager.save_context_stats({"promptTokenCount": 150000})

            body = {
                "messages": [
                    {
                        "role": "user",
                        "id": "u1",
                        "updated_at": 1700000010,
                        "content": [
                            {"type": "text", "text": "analyse"},
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="},
                            },
                        ],
                    }
                ],
                "metadata": {"chat_id": "c_orch_img", "user_message_id": "u1"},
            }
            with mock.patch.object(
                orch_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=[]),
            ):
                final_contents = await orch.prepare_context(
                    body=body,
                    chat_id="c_orch_img",
                    target_model="MODEL_APOLLO",
                    __metadata__=body["metadata"],
                    events=None,
                    lang="fr",
                )

        last_content = body["messages"][-1]["content"]
        self.assertIsInstance(last_content, list)
        self.assertGreaterEqual(len(last_content), 3)
        self.assertEqual(last_content[0]["type"], "text")
        self.assertIn('<artifact id="AEC_evenement_systeme"', last_content[0]["text"])

        user_parts = [
            p
            for msg in final_contents
            if msg.get("role") == "user"
            for p in msg.get("parts", [])
        ]
        self.assertTrue(
            any(
                isinstance(p, dict)
                and p.get("inlineData") == {"mimeType": "image/png", "data": "iVBORw0KGgo="}
                for p in user_parts
            )
        )

    async def test_channel_human_message_passes_user_message_with_files_to_echo0(self) -> None:
        self._enter_isolated_users_root()
        stubs = _make_fake_open_webui_and_sqlalchemy()
        with mock.patch.dict(sys.modules, stubs):
            svc = _load_module(
                "open_webui.echo.channels_service",
                ECHO_UI_BACKEND / "open_webui" / "echo" / "channels_service.py",
            )
            files_payload = [
                {
                    "id": "img-1",
                    "type": "file",
                    "content_type": "image/png",
                    "name": "capture.png",
                }
            ]
            persisted_user_message = {
                "id": "msg-human-1",
                "role": "user",
                "content": "<@M:echo_orchestrator|Écho> analyse cette image",
                "files": files_payload,
            }
            persisted_stub = {
                "msg_id": "msg-human-1",
                "gender": "M",
                "role_label": "Membre",
                "speaker_name": "Wilfried",
                "user_message": persisted_user_message,
            }
            chat_obj = types.SimpleNamespace(
                id="chan-1",
                meta={"channel": {"members": {"u1": {"status": "joined", "is_echo_active": False}}}},
            )
            req = types.SimpleNamespace(app=types.SimpleNamespace())
            user = types.SimpleNamespace(id="u1", name="Wilfried")

            trigger_mock = mock.AsyncMock(return_value=None)
            with (
                mock.patch.object(svc, "_require_channel_chat", new=mock.AsyncMock(return_value=chat_obj)),
                mock.patch.object(svc, "_require_joined_member", return_value={"status": "joined"}),
                mock.patch.object(
                    svc,
                    "_persist_and_seal_channel_user_message",
                    new=mock.AsyncMock(return_value=persisted_stub),
                ),
                mock.patch.object(
                    svc,
                    "parse_channel_message_signals",
                    return_value={"direct_trigger_echo0": True, "mentions": []},
                ),
                mock.patch.object(svc, "_record_channel_activity", new=mock.AsyncMock(return_value=None)),
                mock.patch.object(svc, "_cancel_channel_debounce"),
                mock.patch.object(svc, "_arm_channel_debounce"),
                mock.patch.object(svc, "_trigger_echo0_turn", new=trigger_mock),
            ):
                resp = await svc.post_human_channel_message(
                    req,
                    user,
                    "chan-1",
                    content="<@M:echo_orchestrator|Écho> analyse cette image",
                    files=files_payload,
                    lang="fr",
                )
                await asyncio.sleep(0)

            self.assertTrue(resp["direct_trigger_echo0"])
            trigger_mock.assert_awaited_once()
            call_kwargs = trigger_mock.call_args.kwargs
            self.assertEqual(call_kwargs["user_message"], persisted_user_message)
            self.assertEqual(call_kwargs["user_message"]["files"], files_payload)


for _p in (str(LIBS_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class TestIngestionMultimodalLimit(unittest.IsolatedAsyncioTestCase):
    """Vérifie le court-circuit à 30 Mo des médias volumineux et le Source ID INDEXED."""

    def _enter_isolated_users_root(self) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        users_root = os.path.join(tmp.name, "users")
        os.makedirs(users_root, exist_ok=True)
        for p in (
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
        ):
            p.start()
            self.addCleanup(p.stop)
        return users_root

    def _load_filter_with_stubs(self) -> Any:
        stubs = _make_fake_open_webui_and_sqlalchemy()
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        return _load_module(
            "echo_test_ncf_multimodal_limit",
            FILTERS_DIR / "new_context_filter.py",
        )

    async def test_large_video_bypasses_smart_context_to_indexed(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        file_id = "vid-large-1"
        filename = "interview.mp4"
        mp4_path = os.path.join(tmp.name, filename)
        with open(mp4_path, "wb") as fh:
            fh.write(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

        pipeline = echo_ingestion.EchoIngestionPipeline()
        events = types.SimpleNamespace(
            running=mock.AsyncMock(),
            major=mock.AsyncMock(),
            error=mock.AsyncMock(),
            clear_running=mock.AsyncMock(),
        )
        file_obj = {
            "id": file_id,
            "name": filename,
            "mime_type": "video/mp4",
            "file": {"id": file_id, "path": mp4_path, "meta": {"name": filename, "content_type": "video/mp4"}},
        }

        orig_getsize = os.path.getsize

        def _fake_getsize(p: str) -> int:
            if os.path.normpath(str(p)) == os.path.normpath(mp4_path):
                return echo_constants.ECHO_MULTIMODAL_MAX_BYTES + 1
            return orig_getsize(p)

        with (
            mock.patch.object(pipeline, "_sync_file_to_global_vault", return_value=mp4_path),
            mock.patch("os.path.getsize", side_effect=_fake_getsize),
            mock.patch.object(echo_ingestion, "get_gemini_mime", return_value=("video/mp4", True)),
            mock.patch.object(pipeline, "_index_and_summarize_streamed", new=mock.AsyncMock()) as mock_smart,
            mock.patch.object(echo_ingestion.EchoEngineRouter, "stream", new=mock.AsyncMock()) as mock_stream,
        ):
            res = await pipeline.process_file_task("u_vid", file_obj, "c_vid", events, lang="fr")

        mock_smart.assert_not_called()
        mock_stream.assert_not_called()
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("type"), echo_constants.FILE_INGESTION_STATUS["INDEXED"])
        self.assertEqual(res.get("source_id"), file_id)
        self.assertEqual(res.get("fid"), file_id)

        expected_msg = echo_i18n.t(
            "echo.lib.ingestion.indexed_large_media",
            "fr",
            filename=filename,
        )
        events.running.assert_awaited_with(expected_msg)
        self.assertIn(filename, expected_msg)

    async def test_medium_video_within_limit_uses_smart_context(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        file_id = "vid-medium-1"
        filename = "clip_30mb.mp4"
        mp4_path = os.path.join(tmp.name, filename)
        with open(mp4_path, "wb") as fh:
            fh.write(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

        pipeline = echo_ingestion.EchoIngestionPipeline()
        events = types.SimpleNamespace(
            running=mock.AsyncMock(),
            major=mock.AsyncMock(),
            error=mock.AsyncMock(),
            clear_running=mock.AsyncMock(),
        )
        file_obj = {
            "id": file_id,
            "name": filename,
            "mime_type": "video/mp4",
            "file": {"id": file_id, "path": mp4_path, "meta": {"name": filename, "content_type": "video/mp4"}},
        }
        smart_res = {
            "status": "success",
            "type": echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"],
            "source_id": file_id,
            "fid": file_id,
            "name": filename,
            "mime": "video/mp4",
            "storage_path": mp4_path,
            "content": "<artifact id=\"AEC_smart_context\">ok</artifact>",
        }

        orig_getsize = os.path.getsize

        def _fake_getsize(p: str) -> int:
            if os.path.normpath(str(p)) == os.path.normpath(mp4_path):
                return echo_constants.ECHO_MULTIMODAL_MAX_BYTES
            return orig_getsize(p)

        with (
            mock.patch.object(pipeline, "_sync_file_to_global_vault", return_value=mp4_path),
            mock.patch("os.path.getsize", side_effect=_fake_getsize),
            mock.patch.object(echo_ingestion, "get_gemini_mime", return_value=("video/mp4", True)),
            mock.patch.object(
                pipeline, "_index_and_summarize_streamed", new=mock.AsyncMock(return_value=smart_res)
            ) as mock_smart,
        ):
            res = await pipeline.process_file_task("u_vid", file_obj, "c_vid", events, lang="fr")

        mock_smart.assert_awaited_once()
        self.assertEqual(res.get("type"), echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"])

    async def test_large_text_file_still_uses_smart_context(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        file_id = "txt-large-1"
        filename = "big_log.txt"
        txt_path = os.path.join(tmp.name, filename)
        with open(txt_path, "w", encoding="utf-8") as fh:
            fh.write("ligne test\n")

        pipeline = echo_ingestion.EchoIngestionPipeline()
        events = types.SimpleNamespace(
            running=mock.AsyncMock(),
            major=mock.AsyncMock(),
            error=mock.AsyncMock(),
            clear_running=mock.AsyncMock(),
        )
        file_obj = {
            "id": file_id,
            "name": filename,
            "mime_type": "text/plain",
            "file": {"id": file_id, "path": txt_path, "meta": {"name": filename, "content_type": "text/plain"}},
        }
        smart_res = {
            "status": "success",
            "type": echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"],
            "source_id": file_id,
            "fid": file_id,
            "name": filename,
            "mime": "text/plain",
            "storage_path": txt_path,
            "content": "<artifact id=\"AEC_smart_context\">ok</artifact>",
        }

        orig_getsize = os.path.getsize

        def _fake_getsize(p: str) -> int:
            if os.path.normpath(str(p)) == os.path.normpath(txt_path):
                return echo_constants.ECHO_MULTIMODAL_MAX_BYTES + 1024
            return orig_getsize(p)

        with (
            mock.patch.object(pipeline, "_sync_file_to_global_vault", return_value=txt_path),
            mock.patch("os.path.getsize", side_effect=_fake_getsize),
            mock.patch.object(echo_ingestion, "get_gemini_mime", return_value=("text/plain", True)),
            mock.patch.object(echo_ingestion, "is_text_mime", return_value=True),
            mock.patch.object(
                pipeline, "_move_to_codex_and_commit", new=mock.AsyncMock(return_value=txt_path)
            ),
            mock.patch.object(
                pipeline, "_index_and_summarize_streamed", new=mock.AsyncMock(return_value=smart_res)
            ) as mock_smart,
        ):
            res = await pipeline.process_file_task("u_txt", file_obj, "c_txt", events, lang="fr")

        mock_smart.assert_awaited_once()
        self.assertEqual(res.get("type"), echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"])

    async def test_new_context_filter_injects_source_id_for_indexed_and_rehydrates(self) -> None:
        self._enter_isolated_users_root()
        ncf_mod = self._load_filter_with_stubs()

        user_id = "u_indexed_src"
        chat_id = "c_indexed_src"
        fid = "vid-indexed-42"

        # (a) Upload initial d'un fichier INDEXED via EchoIngestionPipeline
        global_files_dir = echo_paths.get_echo_global_path(user_id, "files")
        os.makedirs(global_files_dir, exist_ok=True)
        upload_path = os.path.join(global_files_dir, f"{fid}_interview.mp4")
        with open(upload_path, "wb") as fh:
            fh.write(b"\x00\x00\x00\x18ftypmp42")

        pipeline_res = {
            "status": "success",
            "type": echo_constants.FILE_INGESTION_STATUS["INDEXED"],
            "fid": fid,
            "source_id": fid,
            "name": "interview.mp4",
            "mime": "video/mp4",
        }
        fake_ingestion_mod = types.ModuleType("echo_ingestion")

        class _FakeIngestionPipeline:
            def __init__(self, valves: Any = None) -> None:
                self.valves = valves

            async def process_file_task(
                self, uid: str, f_obj: dict, cid: str, events: Any, lang: str = "fr"
            ) -> dict:
                return dict(pipeline_res)

        fake_ingestion_mod.EchoIngestionPipeline = _FakeIngestionPipeline

        with (
            mock.patch.dict(sys.modules, {"echo_ingestion": fake_ingestion_mod}),
            mock.patch.object(ncf_mod, "wait_for_chat_clone", new=mock.AsyncMock(return_value=None)),
            mock.patch.object(
                ncf_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=[]),
            ),
        ):
            flt = ncf_mod.Filter()
            body_a = {
                "messages": [{"role": "user", "id": "m1", "content": "Analyse cette vidéo"}],
                "files": [{"id": fid, "name": "interview.mp4", "content_type": "video/mp4"}],
                "metadata": {"chat_id": chat_id},
            }
            meta_a = {
                "chat_id": chat_id,
                "user_message_id": "m1",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-16 12:00:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            }
            res_a = await flt.inlet(body_a, __user__={"id": user_id, "name": "Alice"}, __metadata__=meta_a)

        draft_a = res_a["metadata"].get("_echo_user_parts_draft") or []
        draft_text_a = "\n".join(p.get("text", "") for p in draft_a if isinstance(p, dict) and "text" in p)
        self.assertIn('<artifact id="AEC_evenement_systeme"', draft_text_a)
        self.assertIn(f"Source ID: {fid}", draft_text_a)

        # (b) Réhydratation via files_already_processed (resource status="indexed", resource_type="binary", summary=None)
        vault_dir = echo_paths.get_echo_session_path(user_id, chat_id, "files")
        os.makedirs(vault_dir, exist_ok=True)
        vault_path = os.path.join(vault_dir, f"{fid}_interview.mp4")
        with open(vault_path, "wb") as fh:
            fh.write(b"\x00\x00\x00\x18ftypmp42")

        sm = echo_state_manager.EchoStateManager(user_id=user_id, chat_id=chat_id)
        sm.save_resource(
            id=fid,
            name="interview.mp4",
            resource_type="binary",
            status=echo_constants.FILE_INGESTION_STATUS["INDEXED"],
            mime="video/mp4",
            summary=None,
            storage_path=vault_path,
        )
        stored = sm.get_resource(fid)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.get("status"), "indexed")
        self.assertEqual(stored.get("resource_type"), "binary")
        self.assertIsNone(stored.get("summary"))

        with (
            mock.patch.object(ncf_mod, "wait_for_chat_clone", new=mock.AsyncMock(return_value=None)),
            mock.patch.object(
                ncf_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=[]),
            ),
        ):
            flt_b = ncf_mod.Filter()
            body_b = {
                "messages": [{"role": "user", "id": "m2", "content": "Regarde le début"}],
                "files": [{"id": fid, "name": "interview.mp4", "content_type": "video/mp4"}],
                "metadata": {"chat_id": chat_id},
            }
            meta_b = {
                "chat_id": chat_id,
                "user_message_id": "m2",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-16 12:05:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            }
            res_b = await flt_b.inlet(body_b, __user__={"id": user_id, "name": "Alice"}, __metadata__=meta_b)

        draft_b = res_b["metadata"].get("_echo_user_parts_draft") or []
        draft_text_b = "\n".join(p.get("text", "") for p in draft_b if isinstance(p, dict) and "text" in p)
        self.assertIn('<artifact id="AEC_evenement_systeme"', draft_text_b)
        self.assertIn(f"Source ID: {fid}", draft_text_b)


if __name__ == "__main__":
    unittest.main()
