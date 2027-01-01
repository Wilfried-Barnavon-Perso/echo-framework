# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires affichage fichiers Codex, download_broker, navigation et durcissement outil."""

from __future__ import annotations

import asyncio
import os
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock
import httpx
import yaml
from fastapi import FastAPI
import importlib.util
import sys
import tempfile

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'VERSION').is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _codex_test_helpers import IsolatedCodexTestMixin, REPO_ROOT, cleanup_loaded_modules, ensure_libs_sys_path, load_codex_router_module, load_echo_storage_module, load_module_with_stubs  # noqa: E402
import echo_db_schema  # noqa: E402
from engines._gemini_shared import codec as gemini_codec  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_core  # noqa: E402
from echo_codex_git import CodexRepo  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    global echo_codex_tool, strategic_planner
    _ISOLATION_GUARD.snapshot()
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    echo_codex_tool = _load_tool_module("echo_codex_tool", "echo_codex_tool.py")
    strategic_planner = _load_tool_module("strategic_planner", "strategic_planner.py")


def tearDownModule() -> None:
    global echo_codex_tool, strategic_planner
    echo_codex_tool = None
    strategic_planner = None
    _ISOLATION_GUARD.restore()


ensure_libs_sys_path()


_ORIG_OS_SYMLINK = os.symlink


def _create_symlink_or_hardlink(target: str, link_path: str) -> bool:
    """Crée un symlink réel si possible, sinon un hardlink sous Windows sans privilège."""
    try:
        _ORIG_OS_SYMLINK(target, link_path)
        return True
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            os.link(target, link_path)
            return False
        raise


class TestCodexFilesDisplayHttp(unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin):
    """Tests HTTP FastAPI pour /tree, /file et /download sur workspace=files."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_test_files_storage_mod")
        cls.router_mod = load_codex_router_module(
            cls.storage_mod, mod_name="echo_test_files_codex_router"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_files_codex_router", "echo_test_files_storage_mod")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=True)
        self.uid = "user_files_display"
        self.cid = "chat_files_display"
        self.user = types.SimpleNamespace(id=self.uid, role="user", name="QA")
        echo_db_schema.ensure_db(
            echo_paths.get_echo_db_path(self.uid, self.cid),
            echo_db_schema.DB_KIND_SESSION,
        )
        self.sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)

        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/echo/v1/codex")
        self.app.dependency_overrides[self.router_mod.get_verified_user] = lambda: self.user

    def tearDown(self) -> None:
        self._stop_isolation()

    async def test_tree_files_display_meta_exclusions_and_sorting(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        global_files_dir = echo_paths.get_echo_global_path(self.uid, "files")
        os.makedirs(files_dir, exist_ok=True)
        os.makedirs(global_files_dir, exist_ok=True)

        uuid_std = str(uuid.uuid4())
        uuid_long = str(uuid.uuid4())

        std_disk_name = f"{uuid_std}_rapport.pdf"
        long_disk_name = f"{uuid_long}.pdf"
        clean_broker_name = "f589cf50_invite.ics"
        legacy_broker_name = "fc8a0339_invite.ics"
        date_prefixed_name = "20260412_facture.pdf"
        tmp_artifact_name = "tmp_stream_08c2f19a.txt"
        conv_artifact_name = "doc_converted.md"

        # Symlink (ou hardlink fallback WinError 1314) depuis users/{uid}/files vers chats/{cid}/files
        global_ics_path = os.path.join(global_files_dir, clean_broker_name)
        with open(global_ics_path, "wb") as fp:
            fp.write(b"BEGIN:VCALENDAR\nEND:VCALENDAR\n")
        _create_symlink_or_hardlink(
            global_ics_path, os.path.join(files_dir, clean_broker_name)
        )

        disk_specs = [
            (std_disk_name, b"%PDF-std", 1700000100),
            (long_disk_name, b"%PDF-long", 1700000500),
            (legacy_broker_name, b"BEGIN:VCALENDAR\nEND:VCALENDAR\n", 1700000200),
            (date_prefixed_name, b"%PDF-date", 1700000300),
            (tmp_artifact_name, b"transient", 1700000600),
            (conv_artifact_name, b"# converted", 1700000700),
        ]
        for fname, raw, mtime in disk_specs:
            fpath = os.path.join(files_dir, fname)
            with open(fpath, "wb") as fp:
                fp.write(raw)
            os.utime(fpath, (mtime, mtime))

        clean_ics_chat_path = os.path.join(files_dir, clean_broker_name)
        os.utime(global_ics_path, (1700000400, 1700000400))
        if not os.path.islink(clean_ics_chat_path):
            os.utime(clean_ics_chat_path, (1700000400, 1700000400))

        self.sm.save_resource(
            id=uuid_std,
            name="rapport.pdf",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=os.path.join(files_dir, std_disk_name),
        )
        self.sm.save_resource(
            id=uuid_long,
            name="mon_tres_long_rapport.pdf",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=os.path.join(files_dir, long_disk_name),
        )
        self.sm.save_resource(
            id="f589cf50",
            name="invite.ics",
            resource_type="binary",
            status="pending_ingestion",
            storage_path=global_ics_path,
        )
        self.sm.save_resource(
            id="fc8a0339",
            name="fc8a0339_invite.ics",
            resource_type="binary",
            status="pending_ingestion",
            storage_path=os.path.join(files_dir, legacy_broker_name),
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            resp = await client.get(
                f"/echo/v1/codex/{self.cid}/tree",
                params={"workspace": "files"},
            )

        self.assertEqual(resp.status_code, 200)
        entries = resp.json()["entries"]
        returned_paths = [e["path"] for e in entries]

        # Exclusions des artéfacts internes de /tree mais conservation physique sur disque
        self.assertNotIn(tmp_artifact_name, returned_paths)
        self.assertNotIn(conv_artifact_name, returned_paths)
        self.assertTrue(os.path.isfile(os.path.join(files_dir, tmp_artifact_name)))
        self.assertTrue(os.path.isfile(os.path.join(files_dir, conv_artifact_name)))

        # Tri chronologique décroissant (updated_at desc)
        self.assertEqual(
            returned_paths,
            [
                long_disk_name,
                clean_broker_name,
                date_prefixed_name,
                legacy_broker_name,
                std_disk_name,
            ],
        )

        by_path = {e["path"]: e for e in entries}
        self.assertEqual(by_path[std_disk_name]["name"], "rapport.pdf")
        self.assertEqual(by_path[std_disk_name]["file_id"], uuid_std)
        self.assertEqual(by_path[std_disk_name]["short_id"], uuid_std[:8])

        self.assertEqual(by_path[long_disk_name]["name"], "mon_tres_long_rapport.pdf")
        self.assertEqual(by_path[long_disk_name]["file_id"], uuid_long)
        self.assertEqual(by_path[long_disk_name]["short_id"], uuid_long[:8])

        self.assertEqual(by_path[clean_broker_name]["name"], "invite.ics")
        self.assertEqual(by_path[clean_broker_name]["file_id"], "f589cf50")
        self.assertEqual(by_path[clean_broker_name]["short_id"], "f589cf50")

        self.assertEqual(by_path[legacy_broker_name]["name"], "invite.ics")
        self.assertEqual(by_path[legacy_broker_name]["file_id"], "fc8a0339")
        self.assertEqual(by_path[legacy_broker_name]["short_id"], "fc8a0339")

        self.assertEqual(by_path[date_prefixed_name]["name"], "20260412_facture.pdf")
        self.assertEqual(by_path[date_prefixed_name]["file_id"], "")
        self.assertEqual(by_path[date_prefixed_name]["short_id"], "")

    async def test_tree_files_validates_symlink_inside_global_files_without_session_db(self) -> None:
        orphan_cid = "chat_no_db"
        files_dir = echo_paths.get_echo_session_path(self.uid, orphan_cid, "files")
        global_files_dir = echo_paths.get_echo_global_path(self.uid, "files")
        os.makedirs(files_dir, exist_ok=True)
        os.makedirs(global_files_dir, exist_ok=True)

        db_path = echo_paths.get_echo_db_path(self.uid, orphan_cid)
        self.assertFalse(os.path.exists(db_path))

        uid4 = str(uuid.uuid4())
        disk_uuid_name = f"{uid4}_note.txt"
        date_name = "20260412_facture.pdf"
        with open(os.path.join(global_files_dir, disk_uuid_name), "w", encoding="utf-8") as fp:
            fp.write("hello")
        with open(os.path.join(files_dir, date_name), "wb") as fp:
            fp.write(b"%PDF")

        # Simule un symlink valide vers users/{uid}/files/ même si WinError 1314 empêche os.symlink
        fake_entry = mock.MagicMock()
        fake_entry.name = disk_uuid_name
        fake_entry.path = os.path.join(files_dir, disk_uuid_name)
        fake_entry.is_symlink.return_value = True
        fake_entry.is_dir.return_value = False
        fake_entry.stat.return_value = os.stat(os.path.join(global_files_dir, disk_uuid_name))

        real_entry = mock.MagicMock()
        real_entry.name = date_name
        real_entry.path = os.path.join(files_dir, date_name)
        real_entry.is_symlink.return_value = False
        real_entry.is_dir.return_value = False
        real_entry.stat.return_value = os.stat(os.path.join(files_dir, date_name))

        orig_realpath = self.router_mod.os.path.realpath

        def _fake_realpath(p: str) -> str:
            if p == fake_entry.path:
                return orig_realpath(os.path.join(global_files_dir, disk_uuid_name))
            return orig_realpath(p)

        with (
            mock.patch.object(self.router_mod.os, "scandir", return_value=[fake_entry, real_entry]),
            mock.patch.object(self.router_mod.os.path, "realpath", side_effect=_fake_realpath),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    f"/echo/v1/codex/{orphan_cid}/tree",
                    params={"workspace": "files"},
                )

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(os.path.exists(db_path))
        by_path = {e["path"]: e for e in resp.json()["entries"]}
        self.assertEqual(by_path[disk_uuid_name]["name"], "note.txt")
        self.assertEqual(by_path[disk_uuid_name]["file_id"], uid4)
        self.assertEqual(by_path[date_name]["name"], date_name)
        self.assertEqual(by_path[date_name]["file_id"], "")

    async def test_get_file_and_download_files_return_clean_display_name(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(files_dir, exist_ok=True)

        uuid_long = str(uuid.uuid4())
        long_disk_name = f"{uuid_long}.py"
        fpath = os.path.join(files_dir, long_disk_name)
        payload_bytes = b"print('echo files')\n"
        with open(fpath, "wb") as fp:
            fp.write(payload_bytes)

        self.sm.save_resource(
            id=uuid_long,
            name="mon_script_tres_long.py",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path=fpath,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            file_resp = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "files", "path": long_disk_name},
            )
            dl_resp = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "files", "path": long_disk_name},
            )

        self.assertEqual(file_resp.status_code, 200)
        file_json = file_resp.json()
        self.assertEqual(file_json["path"], long_disk_name)
        self.assertEqual(file_json["display_name"], "mon_script_tres_long.py")
        self.assertEqual(file_json["file_id"], uuid_long)
        self.assertEqual(file_json["language"], "python")

        self.assertEqual(dl_resp.status_code, 200)
        cd = dl_resp.headers.get("content-disposition", "")
        self.assertIn("mon_script_tres_long.py", cd)
        self.assertNotIn(uuid_long, cd)
        self.assertEqual(dl_resp.content, payload_bytes)


class TestNavigationEngineAnalyzeWebPageMemoryStream(
    unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin
):
    """Tests navigation_engine_tool.analyze_web_page : aucun tmp_stream_*.txt et libération mémoire."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.nav_mod = load_module_with_stubs(
            "echo_test_navigation_engine_tool",
            REPO_ROOT / "12-owui-tools" / "navigation_engine_tool.py",
            {},
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_navigation_engine_tool")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.uid = "user_nav"
        self.cid = "chat_nav"
        echo_db_schema.ensure_db(
            echo_paths.get_echo_db_path(self.uid, self.cid),
            echo_db_schema.DB_KIND_SESSION,
        )
        gemini_codec._MEM_STREAM_BUFFERS.clear()
        self.tools = self.nav_mod.Tools()

    def tearDown(self) -> None:
        gemini_codec._MEM_STREAM_BUFFERS.clear()
        self._stop_isolation()

    def _build_fake_browser_cls(self):
        class _FakeBrowser:
            def __init__(self, *args, **kwargs):
                pass

            async def action_browser_control(self, command: str, value: str):
                return {"http_status": 200, "http_status_text": "OK"}

            async def action_inspect_page(self, target: str):
                return {"content": "# Page Title\nContenu extrait."}

            async def reset_session(self):
                return None

        return _FakeBrowser

    async def test_analyze_web_page_success_uses_memory_stream_without_tmp_file(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        captured_inline: list[str] = []

        async def _fake_cascade(**kwargs):
            parts = kwargs["payload"]["contents"][0]["parts"]
            inline_data = parts[1]["inlineData"]["data"]
            captured_inline.append(inline_data)
            self.assertEqual(len(gemini_codec._MEM_STREAM_BUFFERS), 1)
            return (
                {"candidates": [{"content": {"parts": [{"text": "Synthèse OK"}]}}]},
                "MODEL_APOLLO",
                None,
            )

        async def _noop_emitter(evt):
            return None

        with (
            mock.patch.object(self.nav_mod, "_verify_engine_status", mock.AsyncMock(return_value=True)),
            mock.patch.object(self.nav_mod, "EchoBrowserLib", self._build_fake_browser_cls()),
            mock.patch.object(
                self.nav_mod, "dispatch_tool_cascade", side_effect=_fake_cascade
            ),
        ):
            res = await self.tools.analyze_web_page(
                url="https://example.com",
                query="Résumer la page",
                __user__={"id": self.uid},
                __metadata__={"chat_id": self.cid},
                __event_emitter__=_noop_emitter,
            )

        self.assertIn("Synthèse OK", str(res))
        self.assertEqual(len(captured_inline), 1)
        self.assertTrue(captured_inline[0].startswith("___ECHO_STREAM_MEM___"))
        self.assertEqual(len(gemini_codec._MEM_STREAM_BUFFERS), 0)
        if os.path.isdir(files_dir):
            self.assertEqual(
                [n for n in os.listdir(files_dir) if n.startswith("tmp_stream_")],
                [],
            )

    async def test_analyze_web_page_releases_memory_stream_on_cascade_exception(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")

        async def _failing_cascade(**kwargs):
            self.assertEqual(len(gemini_codec._MEM_STREAM_BUFFERS), 1)
            raise RuntimeError("boom")

        async def _noop_emitter(evt):
            return None

        with (
            mock.patch.object(self.nav_mod, "_verify_engine_status", mock.AsyncMock(return_value=True)),
            mock.patch.object(self.nav_mod, "EchoBrowserLib", self._build_fake_browser_cls()),
            mock.patch.object(
                self.nav_mod, "dispatch_tool_cascade", side_effect=_failing_cascade
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                await self.tools.analyze_web_page(
                    url="https://example.com",
                    query="Résumer la page",
                    __user__={"id": self.uid},
                    __metadata__={"chat_id": self.cid},
                    __event_emitter__=_noop_emitter,
                )

        self.assertEqual(len(gemini_codec._MEM_STREAM_BUFFERS), 0)
        if os.path.isdir(files_dir):
            self.assertEqual(
                [n for n in os.listdir(files_dir) if n.startswith("tmp_stream_")],
                [],
            )


class TestDownloadBrokerResourceNames(
    unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin
):
    """Tests download_broker.process_downloads : noms propres en DB et préfixe sur disque."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.broker_mod = load_module_with_stubs(
            "echo_test_download_broker",
            REPO_ROOT / "25-docker-download-broker" / "download_broker.py",
            {},
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_download_broker")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.uid = "user_broker"
        self.cid = "chat_broker"
        self.dl_root = os.path.join(self.tmp_root, "downloads")
        os.makedirs(self.dl_root, exist_ok=True)
        echo_db_schema.ensure_db(
            echo_paths.get_echo_db_path(self.uid, self.cid),
            echo_db_schema.DB_KIND_SESSION,
        )
        self.sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)

    def tearDown(self) -> None:
        self._stop_isolation()

    async def test_process_downloads_saves_clean_names_and_keeps_prefixed_storage(self) -> None:
        cid_dl = Path(self.dl_root) / self.uid / self.cid
        n8n_file = cid_dl / "n8n" / "wf42" / "export.csv"
        browser_file = cid_dl / "browser" / "a1b2c3d4_capture.png"
        mcp_file = cid_dl / "mcp" / "11223344_invite.ics"

        for fpath, content in (
            (n8n_file, b"a,b\n1,2\n"),
            (browser_file, b"\x89PNG\r\n\x1a\n"),
            (mcp_file, b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"),
        ):
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_bytes(content)
            old_ts = time.time() - 10
            os.utime(fpath, (old_ts, old_ts))

        real_path_cls = Path
        dl_root_str = self.dl_root

        def _patched_path(arg, *args, **kwargs):
            if arg == "/app/downloads" and not args and not kwargs:
                return real_path_cls(dl_root_str)
            return real_path_cls(arg, *args, **kwargs)

        symlink_calls: list[tuple[str, str]] = []

        def _safe_symlink(src: str, dst: str) -> None:
            symlink_calls.append((src, dst))
            _create_symlink_or_hardlink(src, dst)

        with (
            mock.patch.object(self.broker_mod, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(self.broker_mod, "Path", side_effect=_patched_path),
            mock.patch.object(self.broker_mod.os, "symlink", side_effect=_safe_symlink),
        ):
            await self.broker_mod.process_downloads()

        resources = {r["id"]: r for r in self.sm.get_resources()}
        self.assertEqual(len(resources), 3)

        # Browser
        self.assertIn("a1b2c3d4", resources)
        r_browser = resources["a1b2c3d4"]
        self.assertEqual(r_browser["name"], "capture.png")
        self.assertEqual(os.path.basename(r_browser["storage_path"]), "a1b2c3d4_capture.png")
        self.assertTrue(os.path.isfile(r_browser["storage_path"]))

        # MCP
        self.assertIn("11223344", resources)
        r_mcp = resources["11223344"]
        self.assertEqual(r_mcp["name"], "invite.ics")
        self.assertEqual(os.path.basename(r_mcp["storage_path"]), "11223344_invite.ics")
        self.assertTrue(os.path.isfile(r_mcp["storage_path"]))

        # n8n (id généré dynamiquement)
        n8n_res = [r for rid, r in resources.items() if rid not in ("a1b2c3d4", "11223344")]
        self.assertEqual(len(n8n_res), 1)
        r_n8n = n8n_res[0]
        n8n_fid = r_n8n["id"]
        self.assertEqual(r_n8n["name"], "export.csv")
        self.assertEqual(os.path.basename(r_n8n["storage_path"]), f"{n8n_fid}_wf42_export.csv")
        self.assertTrue(os.path.isfile(r_n8n["storage_path"]))

        chat_files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        for res in (r_browser, r_mcp, r_n8n):
            disk_name = os.path.basename(res["storage_path"])
            chat_link = os.path.join(chat_files_dir, disk_name)
            self.assertTrue(os.path.exists(chat_link))
            self.assertIn((res["storage_path"], chat_link), symlink_calls)

    async def test_heartbeat_helpers_and_main_loop(self) -> None:
        hb_path = Path(self.tmp_root) / "download_broker.heartbeat"
        hb_path.write_text("stale\n", encoding="utf-8")

        with mock.patch.object(self.broker_mod, "_HEARTBEAT_PATH", hb_path):
            self.broker_mod._clear_heartbeat()
            self.assertFalse(hb_path.exists())

            self.broker_mod._touch_heartbeat()
            self.assertTrue(hb_path.is_file())
            self.assertEqual(hb_path.read_text(encoding="utf-8").strip(), str(os.getpid()))

            hb_path.write_text("stale\n", encoding="utf-8")
            cleared_before_cycle = False

            async def _fake_process() -> None:
                nonlocal cleared_before_cycle
                cleared_before_cycle = not hb_path.exists()

            async def _stop_after_one_cycle(delay: float) -> None:
                self.assertEqual(delay, self.broker_mod._POLL_INTERVAL_SECONDS)
                raise asyncio.CancelledError()

            with (
                mock.patch.object(self.broker_mod, "process_downloads", side_effect=_fake_process),
                mock.patch.object(self.broker_mod.asyncio, "sleep", side_effect=_stop_after_one_cycle),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await self.broker_mod.main()

            self.assertTrue(cleared_before_cycle)
            self.assertTrue(hb_path.is_file())
            self.assertEqual(hb_path.read_text(encoding="utf-8").strip(), str(os.getpid()))

    def test_stack_echo_download_broker_healthcheck(self) -> None:
        stack_path = REPO_ROOT / "01-config" / "stack-echo.yml"
        stack = yaml.safe_load(stack_path.read_text(encoding="utf-8"))
        hc = stack["services"]["echo-download-broker"]["healthcheck"]
        self.assertEqual(hc["test"][0], "CMD-SHELL")
        self.assertIn("/tmp/download_broker.heartbeat", hc["test"][1])
        self.assertIn("< 30", hc["test"][1])
        self.assertEqual(hc["interval"], "15s")
        self.assertEqual(hc["timeout"], "5s")
        self.assertEqual(hc["retries"], 5)
        self.assertEqual(hc["start_period"], "15s")


echo_codex_tool = None


strategic_planner = None


def _load_tool_module(name: str, filename: str):
    """Charge un module d'outil de 12-owui-tools de manière déterministe."""
    if name in sys.modules:
        return sys.modules[name]
    mod_path = TOOLS_DIR / filename
    spec = importlib.util.spec_from_file_location(name, str(mod_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestCodexHardening(unittest.IsolatedAsyncioTestCase):
    """Couvre pagination géante, déshydratation Base64, plafond net, MAX_TOKENS et sandbox sous-agent."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = self._tmp.name
        self.users_root = os.path.join(self.tmp_root, "users")
        self.data_root = os.path.join(self.tmp_root, "data")
        os.makedirs(self.users_root, exist_ok=True)
        os.makedirs(self.data_root, exist_ok=True)

        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_constants, "ECHO_BASE_DATA_DIR", self.data_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_codex_git, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_codex_tool, "ECHO_USERS_ROOT", self.users_root),
        ]
        for p in self._patches:
            p.start()

        self.uid = "user_test"
        self.cid = "chat_test"
        self.user = {"id": self.uid}
        self.meta = {"chat_id": self.cid}

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _get_repo(self, workspace: str = "main") -> CodexRepo:
        return CodexRepo(self.uid, self.cid, workspace)

    def test_paginate_giant_single_line_utf8(self) -> None:
        """Une ligne unique > ECHO_CODEX_MAX_READ_BYTES (65536 octets) est tronquée en UTF-8 Head+Tail et la pagination avance."""
        giant_payload = "é" * 5000 + "A" * 1213312
        lines = [f"ligne_{i}" for i in range(1, 306)] + [giant_payload] + [
            f"ligne_{i}" for i in range(307, 312)
        ]
        self.assertEqual(len(lines), 311)

        p1 = echo_core.paginate_lines_window(lines, start_line=1)
        self.assertEqual(p1["end_line"], 305)
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_start_line"], 306)
        self.assertEqual(p1["truncated_lines"], [])

        p2 = echo_core.paginate_lines_window(lines, start_line=306)
        self.assertEqual(p2["start_line"], 306)
        self.assertEqual(p2["end_line"], 306)
        self.assertEqual(p2["lines_returned"], 1)
        self.assertEqual(p2["truncated_lines"], [306])
        self.assertTrue(p2["has_more"])
        self.assertEqual(p2["next_start_line"], 307)
        entry_utf8 = p2["selected_lines"][0].encode("utf-8")
        self.assertLessEqual(len(entry_utf8), echo_constants.ECHO_CODEX_MAX_READ_BYTES)
        self.assertIn("TRONQUÉE", p2["selected_lines"][0])

        p3 = echo_core.paginate_lines_window(lines, start_line=307)
        self.assertEqual(p3["start_line"], 307)
        self.assertEqual(p3["end_line"], 311)
        self.assertEqual(p3["truncated_lines"], [])
        self.assertFalse(p3["has_more"])

    def test_dehydrate_and_rehydrate_base64_blobs(self) -> None:
        """Masquage bijectif d'un Data URI Base64 de 1,23 Mo et détection de jeton altéré."""
        blob = "ABCD" * 310000  # 1,24 Mo
        html_doc = f'<html><body><h1>Titre</h1><img src="data:image/jpeg;base64,{blob}"></body></html>'

        masked, slots = echo_core.dehydrate_inline_base64_blobs(html_doc)
        self.assertEqual(len(slots), 1)
        self.assertLess(len(masked), 10000)
        self.assertIn("__ECHO_B64_SLOT_0_", masked)

        restored, dangling = echo_core.rehydrate_inline_base64_blobs(masked, slots)
        self.assertEqual(dangling, [])
        self.assertEqual(restored, html_doc)

        corrupted_doc = masked.replace("__ECHO_B64_SLOT_0_", "__ECHO_B64_SLOT_9_")
        _, dangling_bad = echo_core.rehydrate_inline_base64_blobs(corrupted_doc, slots)
        self.assertTrue(len(dangling_bad) >= 1)

    async def test_edit_codex_assisted_masks_base64_and_preserves_blob(self) -> None:
        """edit_codex(instructions=...) masque le Base64 dans le prompt et le réhydrate sans perte."""
        blob = "EFGH" * 310000  # 1,24 Mo
        html_doc = f'<html><body><h1>Ancien</h1><img src="data:image/jpeg;base64,{blob}"></body></html>'
        repo = self._get_repo("main")
        repo.commit_file("rapport.html", html_doc, "Init html")

        captured_prompts = []

        async def _fake_call_cascade(**kwargs):
            payload = kwargs["payload"]
            user_txt = payload["contents"][0]["parts"][0]["text"]
            captured_prompts.append(user_txt)
            # Récupère le document masqué et modifie seulement le titre
            doc_block = user_txt.split("```html\n", 1)[1].split("\n```\n\n## Instructions", 1)[0]
            edited = doc_block.replace("<h1>Ancien</h1>", "<h1>Nouveau</h1>")
            return (
                {
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": edited}]},
                        }
                    ]
                },
                "MODEL_APOLLO",
                "ok",
            )

        tools = echo_codex_tool.Tools()
        with mock.patch.object(
            echo_codex_tool, "dispatch_tool_cascade", side_effect=_fake_call_cascade
        ):
            res = await tools.edit_codex(
                filename="rapport.html",
                instructions="Remplacer Ancien par Nouveau",
                workspace="main",
                __user__=self.user,
                __metadata__=self.meta,
            )

        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(len(captured_prompts), 1)
        self.assertLess(len(captured_prompts[0]), 15000)
        self.assertNotIn(blob[:64], captured_prompts[0])

        saved = repo.read_file("rapport.html")["content"]
        self.assertEqual(saved, html_doc.replace("<h1>Ancien</h1>", "<h1>Nouveau</h1>"))

    async def test_edit_codex_assisted_rejects_oversized_net_text_preflight(self) -> None:
        """Un fichier texte pur > ECHO_CODEX_ASSISTED_EDIT_MAX_CHARS est refusé avant appel LLM."""
        big_text = "x" * 150000
        repo = self._get_repo("main")
        repo.commit_file("big.txt", big_text, "Init big")

        tools = echo_codex_tool.Tools()
        with mock.patch.object(echo_codex_tool, "dispatch_tool_cascade") as m_call:
            res = await tools.edit_codex(
                filename="big.txt",
                instructions="Ajouter une ligne",
                workspace="main",
                __user__=self.user,
                __metadata__=self.meta,
            )

        m_call.assert_not_called()
        self.assertEqual(res["status"]["status"], "error")
        self.assertEqual(res["status"]["error_code"], "file_too_large_for_assisted_edit")

    async def test_max_tokens_aborts_without_commit_in_codex_and_planner(self) -> None:
        """Une sortie MAX_TOKENS annule l'écriture sans commit dans edit_codex et manage_plan(action='update')."""
        codex_repo = self._get_repo("main")
        orig_py = "def hello():\n    return 'v1'\n"
        codex_repo.commit_file("app.py", orig_py, "Init py")

        plans_repo = self._get_repo("plans")
        plan_id = "plan-1700000000-abcd"
        plan_fname = f"{plan_id}_demo.md"
        orig_plan = f"---\nplan_id: {plan_id}\nstatus: proposed\n---\n\n# Plan Initial\n"
        plans_repo.commit_file(plan_fname, orig_plan, "Init plan")

        async def _truncated_cascade(**kwargs):
            return (
                {
                    "candidates": [
                        {
                            "finishReason": "MAX_TOKENS",
                            "content": {"parts": [{"text": "PARTIAL_TRUNCATED_OUTPUT"}]},
                        }
                    ]
                },
                "MODEL_APOLLO",
                "max_tokens",
            )

        codex_tools = echo_codex_tool.Tools()
        planner_tools = strategic_planner.Tools()

        with mock.patch.object(
            echo_codex_tool, "dispatch_tool_cascade", side_effect=_truncated_cascade
        ):
            res_codex = await codex_tools.edit_codex(
                filename="app.py",
                instructions="Modifier hello",
                workspace="main",
                __user__=self.user,
                __metadata__=self.meta,
            )

        self.assertEqual(res_codex["status"]["error_code"], "output_truncated_max_tokens")
        self.assertEqual(codex_repo.read_file("app.py")["content"], orig_py)

        with mock.patch.object(
            strategic_planner, "dispatch_tool_cascade", side_effect=_truncated_cascade
        ):
            res_plan = await planner_tools.manage_plan(
                action="update",
                plan_id=plan_id,
                instructions="Ajouter une phase",
                __user__=self.user,
                __metadata__=self.meta,
            )

        self.assertEqual(res_plan["status"]["error_code"], "output_truncated_max_tokens")
        self.assertEqual(plans_repo.read_file(plan_fname)["content"], orig_plan)

    async def test_subagent_sandbox_read_edit_root_vs_create_isolation(self) -> None:
        """Sous-agent : read/edit/delete voient la racine sandbox si absent de <sub_sid>/, create isole sous <sub_sid>/."""
        sandbox_repo = self._get_repo("sandbox")
        sandbox_repo.commit_file("build_reco_dossier.py", "print('root_v1')\n", "Init root")
        sandbox_repo.commit_file("dlg_peer/foo.py", "print('peer')\n", "Init peer")

        codex_tools = echo_codex_tool.Tools()
        token = echo_constants.ECHO_SUBAGENT_CONTEXT.set({"sub_sid": "dlg_test01"})
        try:
            r_read = await codex_tools.read_codex(
                filename="build_reco_dossier.py",
                workspace="sandbox",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(r_read["status"]["status"], "success")
            self.assertIn("root_v1", r_read["text"])

            r_edit = await codex_tools.edit_codex(
                filename="build_reco_dossier.py",
                new_content="print('root_v2')\n",
                workspace="sandbox",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(r_edit["status"]["status"], "success")
            self.assertEqual(
                sandbox_repo.read_file("build_reco_dossier.py")["content"],
                "print('root_v2')\n",
            )

            r_create_other = await codex_tools.create_codex(
                filename="other_script.py",
                content="print('isolated')\n",
                workspace="sandbox",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(r_create_other["status"]["status"], "success")
            self.assertEqual(
                sandbox_repo.read_file("dlg_test01/other_script.py")["content"],
                "print('isolated')\n",
            )

            r_create_homonym = await codex_tools.create_codex(
                filename="build_reco_dossier.py",
                content="print('sub_v1')\n",
                workspace="sandbox",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(r_create_homonym["status"]["status"], "success")
            self.assertEqual(
                sandbox_repo.read_file("dlg_test01/build_reco_dossier.py")["content"],
                "print('sub_v1')\n",
            )
            self.assertEqual(
                sandbox_repo.read_file("build_reco_dossier.py")["content"],
                "print('root_v2')\n",
            )
            self.assertEqual(
                sandbox_repo.read_file("dlg_peer/foo.py")["content"],
                "print('peer')\n",
            )
        finally:
            echo_constants.ECHO_SUBAGENT_CONTEXT.reset(token)


class TestOpenCodexUiExplorerFlag(unittest.IsolatedAsyncioTestCase):
    async def _invoke_open_codex_ui(self, **kwargs):
        tools = echo_codex_tool.Tools()
        wm = mock.Mock()
        wm.open_tab = mock.AsyncMock()
        events = mock.Mock()
        events.running = mock.AsyncMock()
        events.error = mock.AsyncMock()
        resolved_ctx = {
            "session_cid": "chat-1",
            "effective_cid": "chat-1",
            "is_remote": False,
            "safe_file": "doc.md",
        }
        with (
            mock.patch.object(
                tools,
                "_resolve_and_verify_file",
                new=mock.AsyncMock(return_value=(resolved_ctx, None)),
            ),
            mock.patch.object(
                echo_codex_tool, "get_window_manager", return_value=wm
            ),
            mock.patch.object(
                echo_codex_tool, "EchoEvents", return_value=events
            ),
        ):
            res = await tools.open_codex_ui(
                filename="doc.md",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
                **kwargs,
            )
        return res, wm

    async def test_open_codex_ui_defaults_to_hidden_explorer(self):
        res, wm = await self._invoke_open_codex_ui()
        wm.open_tab.assert_awaited_once()
        _uid, _cid, kind, payload = wm.open_tab.call_args.args
        self.assertEqual(kind, "echo-codex")
        self.assertIs(payload["showFileExplorer"], False)
        self.assertIs(res["status"]["show_file_explorer"], False)

    async def test_open_codex_ui_explicit_show_file_explorer_true(self):
        res, wm = await self._invoke_open_codex_ui(show_file_explorer=True)
        wm.open_tab.assert_awaited_once()
        _uid, _cid, kind, payload = wm.open_tab.call_args.args
        self.assertEqual(kind, "echo-codex")
        self.assertIs(payload["showFileExplorer"], True)
        self.assertIs(res["status"]["show_file_explorer"], True)


if __name__ == "__main__":
    unittest.main()
