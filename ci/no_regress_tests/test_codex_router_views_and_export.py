# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests QA Phase 4 : Moteur ZIP streaming Codex et routeur export ticket."""

from __future__ import annotations

import io
import os
import stat
import types
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import httpx
from fastapi import FastAPI

from _codex_test_helpers import (  # noqa: E402
    IsolatedCodexTestMixin,
    cleanup_loaded_modules,
    ensure_libs_sys_path,
    load_codex_router_module,
    load_echo_storage_module,
)

import sys
import uuid
ensure_libs_sys_path()

import echo_codex_git  # noqa: E402


_TEST_STORAGE_MOD = "echo_test_export_storage_mod"
_TEST_ROUTER_MOD = "echo_test_export_codex_router"


import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402


def _write_file(base: Path, rel: str, data: bytes) -> Path:
    target = base / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


class TestCodexExportEngine(unittest.TestCase, IsolatedCodexTestMixin):
    """Tests unitaires du moteur de collecte et de streaming ZIP."""

    def setUp(self) -> None:
        self._start_isolation()
        self.uid = "user_zip"
        self.cid = "chat_zip"

    def tearDown(self) -> None:
        self._stop_isolation()

    def test_resolve_root_validation_and_no_side_effects(self) -> None:
        for bad_ws in ("plans", "files", "", "  ", "../evil"):
            with self.assertRaises(ValueError):
                echo_codex_git.resolve_codex_export_root(
                    self.uid, self.cid, bad_ws
                )

        with self.assertRaises(ValueError):
            echo_codex_git.resolve_codex_export_root("", self.cid, "main")
        with self.assertRaises(ValueError):
            echo_codex_git.resolve_codex_export_root(self.uid, "", "main")

        for ws in ("main", "sandbox", "generated"):
            root = echo_codex_git.resolve_codex_export_root(
                self.uid, self.cid, ws
            )
            self.assertFalse(os.path.exists(root))
            self.assertFalse(os.path.exists(os.path.join(root, ".git")))

    def test_collect_entries_filtering_and_dotfiles(self) -> None:
        ws_dir = Path(
            echo_codex_git.resolve_codex_export_root(
                self.uid, self.cid, "main"
            )
        )
        ws_dir.mkdir(parents=True, exist_ok=True)

        expected_files = [
            ".editorconfig",
            ".env",
            ".gitignore",
            "README.md",
            "src/app.py",
        ]
        for rel in expected_files:
            _write_file(ws_dir, rel, f"content:{rel}\n".encode("utf-8"))

        excluded_files = [
            ".git/HEAD",
            ".git/objects/pack/pack-1.idx",
            "node_modules/pkg/index.js",
            ".venv/bin/python",
            "venv/lib/site.py",
            "__pycache__/app.cpython-312.pyc",
            "src/__pycache__/mod.pyc",
            ".pytest_cache/README.md",
            ".tmp/scratch.txt",
        ]
        for rel in excluded_files:
            _write_file(ws_dir, rel, b"excluded")

        collected = echo_codex_git.collect_codex_export_entries(str(ws_dir))
        self.assertEqual([arc for arc, _ in collected], sorted(expected_files))

    def test_symlinks_strictly_excluded_from_collect_and_zip(self) -> None:
        ws_dir = Path(
            echo_codex_git.resolve_codex_export_root(
                self.uid, self.cid, "sandbox"
            )
        )
        outside_dir = Path(self.tmp_root) / "outside_secret"
        ws_dir.mkdir(parents=True, exist_ok=True)
        outside_dir.mkdir(parents=True, exist_ok=True)

        _write_file(ws_dir, "safe.txt", b"safe content")
        secret_file = _write_file(outside_dir, "secret.txt", b"TOP_SECRET")
        leak_file = ws_dir / "leak_file.txt"
        leak_dir = ws_dir / "leak_dir"

        simulated_links: set[str] = set()
        try:
            os.symlink(secret_file, leak_file)
            os.symlink(outside_dir, leak_dir, target_is_directory=True)
        except OSError:
            _write_file(ws_dir, "leak_file.txt", b"TOP_SECRET")
            _write_file(ws_dir, "leak_dir/secret.txt", b"TOP_SECRET")
            simulated_links = {
                os.path.abspath(str(leak_file)),
                os.path.abspath(str(leak_dir)),
            }

        orig_islink = os.path.islink
        orig_lstat = os.lstat

        def _fake_islink(path: os.PathLike | str) -> bool:
            if os.path.abspath(os.fspath(path)) in simulated_links:
                return True
            return orig_islink(path)

        def _fake_lstat(path: os.PathLike | str, *args, **kwargs):
            if os.path.abspath(os.fspath(path)) in simulated_links:
                return os.stat_result(
                    (stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0)
                )
            return orig_lstat(path, *args, **kwargs)

        with ExitStack() as stack:
            if simulated_links:
                stack.enter_context(
                    mock.patch("os.path.islink", side_effect=_fake_islink)
                )
                stack.enter_context(
                    mock.patch("os.lstat", side_effect=_fake_lstat)
                )

            collected = echo_codex_git.collect_codex_export_entries(
                str(ws_dir)
            )
            self.assertEqual([arc for arc, _ in collected], ["safe.txt"])

            raw_zip = b"".join(
                echo_codex_git.iter_codex_zip_stream(str(ws_dir))
            )
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(zf.namelist(), ["safe.txt"])
                self.assertEqual(zf.read("safe.txt"), b"safe content")

            with self.assertRaisesRegex(
                ValueError, "Lien symbolique non autorisé."
            ):
                echo_codex_git._open_regular_file_ro(
                    str(leak_file), follow_symlinks=False
                )

    def test_streaming_zip_integrity_and_compression_methods(self) -> None:
        ws_dir = Path(
            echo_codex_git.resolve_codex_export_root(
                self.uid, self.cid, "main"
            )
        )
        inner_zip_buf = io.BytesIO()
        with zipfile.ZipFile(inner_zip_buf, "w") as izf:
            izf.writestr("inner.txt", "nested")

        payloads = {
            ".env": b"ECHO_MODE=test\n",
            ".gitignore": b"*.pyc\n",
            "empty.txt": b"",
            "notes éà€/mon fichier.txt": (
                "Contenu UTF-8 accentué — €\n" * 20
            ).encode("utf-8"),
            "src/script.py": (b"print('hello world')\n" * 30),
            "assets/logo.png": b"\x89PNG\r\n\x1a\n" + bytes(range(128)),
            "archives/bundle.zip": inner_zip_buf.getvalue(),
        }
        for rel, data in payloads.items():
            _write_file(ws_dir, rel, data)

        chunks = list(
            echo_codex_git.iter_codex_zip_stream(str(ws_dir), chunk_size=64)
        )
        self.assertGreater(len(chunks), 1)
        raw_zip = b"".join(chunks)

        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(sorted(zf.namelist()), sorted(payloads.keys()))
            for rel, expected in payloads.items():
                info = zf.getinfo(rel)
                self.assertEqual(zf.read(rel), expected)
                if rel.endswith((".png", ".zip")):
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                elif rel.endswith((".py", ".txt")):
                    self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)

    def test_zip64_threshold_entries_and_offsets(self) -> None:
        ws_dir = Path(
            echo_codex_git.resolve_codex_export_root(
                self.uid, self.cid, "generated"
            )
        )
        payloads = {
            "part1.bin": b"A" * 160,
            "part2.png": bytes((i % 251 for i in range(180))),
        }
        for rel, data in payloads.items():
            _write_file(ws_dir, rel, data)

        raw_zip = b"".join(
            echo_codex_git.iter_codex_zip_stream(
                str(ws_dir), chunk_size=32, zip64_threshold=64
            )
        )
        self.assertIn(b"\x50\x4b\x06\x06", raw_zip)
        self.assertIn(b"\x50\x4b\x06\x07", raw_zip)

        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            self.assertIsNone(zf.testzip())
            for rel, expected in payloads.items():
                self.assertEqual(zf.read(rel), expected)


class TestCodexExportRouter(
    unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin
):
    """Tests HTTP FastAPI POST /{chat_id}/export-ticket et GET /export/{id}."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module(_TEST_STORAGE_MOD)
        cls.router_mod = load_codex_router_module(
            cls.storage_mod,
            mod_name=_TEST_ROUTER_MOD,
            user_name="QA",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules(_TEST_ROUTER_MOD, _TEST_STORAGE_MOD)

    def setUp(self) -> None:
        self._start_isolation()
        self.uid = "user_export"
        self.cid = "chat_export"
        self.user = types.SimpleNamespace(id=self.uid, role="user", name="QA")
        self.app = FastAPI()
        self.app.include_router(
            self.router_mod.router, prefix="/echo/v1/codex"
        )
        self.app.dependency_overrides[
            self.router_mod.get_verified_user
        ] = lambda: self.user
        with self.router_mod._EXPORT_TICKETS_LOCK:
            self.router_mod._EXPORT_TICKETS.clear()

    def tearDown(self) -> None:
        with self.router_mod._EXPORT_TICKETS_LOCK:
            self.router_mod._EXPORT_TICKETS.clear()
        self._stop_isolation()

    async def test_rejects_non_exportable_and_empty_workspaces(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            for bad_ws in ("plans", "files"):
                resp = await client.post(
                    f"/echo/v1/codex/{self.cid}/export-ticket",
                    params={"workspace": bad_ws},
                )
                self.assertEqual(resp.status_code, 400)

            empty_resp = await client.post(
                f"/echo/v1/codex/{self.cid}/export-ticket",
                params={"workspace": "main"},
            )
            self.assertEqual(empty_resp.status_code, 404)

        main_root = echo_codex_git.resolve_codex_export_root(
            self.uid, self.cid, "main"
        )
        self.assertFalse(os.path.exists(main_root))
        self.assertFalse(os.path.exists(os.path.join(main_root, ".git")))

    async def test_export_ticket_and_streaming_download_single_use(
        self,
    ) -> None:
        for ws in ("main", "sandbox", "generated"):
            root = Path(
                echo_codex_git.resolve_codex_export_root(
                    self.uid, self.cid, ws
                )
            )
            _write_file(root, f"{ws}_hello.txt", f"data:{ws}".encode("utf-8"))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            for ws in ("main", "sandbox", "generated"):
                ticket_resp = await client.post(
                    f"/echo/v1/codex/{self.cid}/export-ticket",
                    params={"workspace": ws},
                )
                self.assertEqual(ticket_resp.status_code, 200)
                body = ticket_resp.json()
                expected_name = f"{ws}_{self.cid}.zip"
                self.assertEqual(body["filename"], expected_name)
                self.assertEqual(body["expires_in"], 60)
                self.assertTrue(body["ticket"])

                dl_resp = await client.get(
                    f"/echo/v1/codex/export/{body['ticket']}"
                )
                self.assertEqual(dl_resp.status_code, 200)
                self.assertIn(
                    "application/zip",
                    dl_resp.headers.get("content-type", ""),
                )
                disp = dl_resp.headers.get("content-disposition", "")
                self.assertIn("attachment", disp)
                self.assertIn(expected_name, disp)
                self.assertEqual(
                    dl_resp.headers.get("x-content-type-options"), "nosniff"
                )
                self.assertEqual(
                    dl_resp.headers.get("cache-control"), "no-store"
                )
                self.assertEqual(
                    dl_resp.headers.get("x-accel-buffering"), "no"
                )

                with zipfile.ZipFile(io.BytesIO(dl_resp.content), "r") as zf:
                    self.assertIsNone(zf.testzip())
                    self.assertEqual(
                        zf.read(f"{ws}_hello.txt"),
                        f"data:{ws}".encode("utf-8"),
                    )

                reuse_resp = await client.get(
                    f"/echo/v1/codex/export/{body['ticket']}"
                )
                self.assertEqual(reuse_resp.status_code, 404)

    async def test_expired_ticket_returns_404(self) -> None:
        root = Path(
            echo_codex_git.resolve_codex_export_root(
                self.uid, self.cid, "main"
            )
        )
        _write_file(root, "app.py", b"print(42)\n")

        now_box = [1000.0]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            with mock.patch.object(
                self.router_mod.time,
                "monotonic",
                side_effect=lambda: now_box[0],
            ):
                ticket_resp = await client.post(
                    f"/echo/v1/codex/{self.cid}/export-ticket",
                    params={"workspace": "main"},
                )
                self.assertEqual(ticket_resp.status_code, 200)
                ticket = ticket_resp.json()["ticket"]

                now_box[0] += 61.0
                expired_resp = await client.get(
                    f"/echo/v1/codex/export/{ticket}"
                )
                self.assertEqual(expired_resp.status_code, 404)


ensure_libs_sys_path()


def _make_fake_markitdown_module(converted_text: str | None = None, side_effect=None):
    """Construit un module factice markitdown exposant MarkItDown."""
    mod = types.ModuleType("markitdown")
    calls: list[str] = []

    class _FakeMarkItDown:
        def convert(self, file_path: str):
            calls.append(file_path)
            if side_effect is not None:
                raise side_effect
            return types.SimpleNamespace(text_content=converted_text)

    mod.MarkItDown = _FakeMarkItDown  # type: ignore[attr-defined]
    mod._calls = calls  # type: ignore[attr-defined]
    return mod


class TestCodexOfficePreview(unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin):
    """Tests unitaires pour le support MIME OOXML et GET /{chat_id}/office-preview."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_test_office_storage_mod")
        cls.router_mod = load_codex_router_module(
            cls.storage_mod, mod_name="echo_test_office_codex_router"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_office_codex_router", "echo_test_office_storage_mod")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=True)
        self.uid = "user_office"
        self.cid = "chat_office"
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

    async def test_ooxml_mime_in_fallback_and_get_codex_file(self) -> None:
        for ext, expected_mime in echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS.items():
            self.assertEqual(self.router_mod._CODEX_FALLBACK_MIME_BY_EXT.get(ext), expected_mime)

        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        docx_path = os.path.join(repo.repo_path, "rapport.docx")
        with open(docx_path, "wb") as fp:
            fp.write(b"PK\x03\x04\x00\x00fake-docx-binary")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            resp = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "main", "path": "rapport.docx"},
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["is_binary"])
        self.assertEqual(
            data["mime_type"],
            echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".docx"],
        )

    async def test_office_preview_nominal_and_empty_and_truncation(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        xlsx_path = os.path.join(repo.repo_path, "budget.xlsx")
        with open(xlsx_path, "wb") as fp:
            fp.write(b"PK\x03\x04fake-xlsx")

        fake_ok = _make_fake_markitdown_module("  # Budget\n\n| A | B |\n|---|---|\n| 1 | 2 |  ")
        with mock.patch.dict(sys.modules, {"markitdown": fake_ok}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp_ok = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": "budget.xlsx"},
                )

        self.assertEqual(resp_ok.status_code, 200)
        self.assertEqual(
            resp_ok.json(),
            {
                "markdown": "# Budget\n\n| A | B |\n|---|---|\n| 1 | 2 |",
                "truncated": False,
                "empty": False,
            },
        )
        self.assertEqual(len(fake_ok._calls), 1)
        self.assertTrue(fake_ok._calls[0].endswith("budget.xlsx"))

        max_chars = self.router_mod._CODEX_OFFICE_PREVIEW_MAX_CHARS
        fake_long = _make_fake_markitdown_module("X" * (max_chars + 125))
        with mock.patch.dict(sys.modules, {"markitdown": fake_long}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp_trunc = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": "budget.xlsx"},
                )

        self.assertEqual(resp_trunc.status_code, 200)
        trunc_json = resp_trunc.json()
        self.assertTrue(trunc_json["truncated"])
        self.assertFalse(trunc_json["empty"])
        self.assertEqual(len(trunc_json["markdown"]), max_chars)

        fake_empty = _make_fake_markitdown_module("   \n\t  ")
        with mock.patch.dict(sys.modules, {"markitdown": fake_empty}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp_empty = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": "budget.xlsx"},
                )

        self.assertEqual(resp_empty.status_code, 200)
        self.assertEqual(
            resp_empty.json(),
            {"markdown": "", "truncated": False, "empty": True},
        )

    async def test_office_preview_rejects_unsupported_ext_oversize_and_traversal(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        for fname, raw in (
            ("notes.txt", b"hello"),
            ("doc.pdf", b"%PDF-1.4"),
            ("big.pptx", b"PK\x03\x04" + b"0" * 64),
        ):
            with open(os.path.join(repo.repo_path, fname), "wb") as fp:
                fp.write(raw)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            resp_txt = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "notes.txt"},
            )
            resp_pdf = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "doc.pdf"},
            )
            resp_trav = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "../../etc/passwd.docx"},
            )
            with mock.patch.object(self.router_mod, "_CODEX_OFFICE_PREVIEW_MAX_BYTES", 16):
                resp_big = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": "big.pptx"},
                )

        self.assertEqual(resp_txt.status_code, 400)
        self.assertEqual(resp_pdf.status_code, 400)
        self.assertEqual(resp_trav.status_code, 400)
        self.assertEqual(resp_big.status_code, 413)

    async def test_office_preview_files_workspace_display_name_docx(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(files_dir, exist_ok=True)
        fid = str(uuid.uuid4())
        disk_path = os.path.join(files_dir, fid)
        with open(disk_path, "wb") as fp:
            fp.write(b"PK\x03\x04docx-payload")

        self.sm.save_resource(
            id=fid,
            name="compte_rendu.docx",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=disk_path,
        )

        fake_mod = _make_fake_markitdown_module("# Compte Rendu\n\nContenu.")
        with mock.patch.dict(sys.modules, {"markitdown": fake_mod}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "files", "path": fid},
                )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {"markdown": "# Compte Rendu\n\nContenu.", "truncated": False, "empty": False},
        )
        self.assertEqual(len(fake_mod._calls), 1)
        self.assertTrue(fake_mod._calls[0].endswith(".docx"))
        self.assertFalse(os.path.exists(fake_mod._calls[0]))

    async def test_office_preview_versioned_commit_and_conversion_failure(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        rel_path = "slides.pptx"
        commit_v1 = repo.commit_file(
            rel_path,
            b"PK\x03\x04\x00slide-v1".decode("latin-1"),
            "Add slides v1",
            is_binary=True,
        )
        self.assertTrue(commit_v1)
        repo.commit_file(
            rel_path,
            b"PK\x03\x04\x00slide-v2".decode("latin-1"),
            "Update slides v2",
            is_binary=True,
        )

        fake_mod = _make_fake_markitdown_module("## Slide 1\n- Point A")
        with mock.patch.dict(sys.modules, {"markitdown": fake_mod}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": rel_path, "commit": commit_v1},
                )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {"markdown": "## Slide 1\n- Point A", "truncated": False, "empty": False},
        )
        self.assertEqual(len(fake_mod._calls), 1)
        self.assertTrue(fake_mod._calls[0].endswith(".pptx"))
        self.assertFalse(os.path.exists(fake_mod._calls[0]))

        fake_err = _make_fake_markitdown_module(side_effect=RuntimeError("corrupt zip"))
        with mock.patch.dict(sys.modules, {"markitdown": fake_err}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp_err = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": rel_path},
                )

        self.assertEqual(resp_err.status_code, 422)

    async def test_ooxml_is_binary_even_when_empty_and_files_dotted_name_fallback(self) -> None:
        docx_mime = echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".docx"]
        self.assertFalse(echo_constants.is_text_mime(docx_mime, ".docx"))

        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        empty_docx = os.path.join(repo.repo_path, "vide.docx")
        with open(empty_docx, "wb") as fp:
            fp.write(b"")

        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(files_dir, exist_ok=True)
        fid = f"{uuid.uuid4()}.xlsx"
        disk_path = os.path.join(files_dir, fid)
        with open(disk_path, "wb") as fp:
            fp.write(b"PK\x03\x04xlsx-payload")
        self.sm.save_resource(
            id=fid,
            name="budget_v1.2",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=disk_path,
        )

        fake_mod = _make_fake_markitdown_module("| A |\n|---|\n| 1 |")
        with mock.patch.dict(sys.modules, {"markitdown": fake_mod}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                r_empty = await client.get(
                    f"/echo/v1/codex/{self.cid}/file",
                    params={"workspace": "main", "path": "vide.docx"},
                )
                r_prev = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "files", "path": fid},
                )

        self.assertEqual(r_empty.status_code, 200)
        self.assertTrue(r_empty.json()["is_binary"])
        self.assertEqual(r_empty.json()["mime_type"], docx_mime)
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.json()["markdown"], "| A |\n|---|\n| 1 |")
        self.assertEqual(len(fake_mod._calls), 1)
        self.assertTrue(fake_mod._calls[0].endswith(".xlsx"))


ensure_libs_sys_path()


class TestCodexGetLogFiltering(unittest.TestCase, IsolatedCodexTestMixin):
    """Tests de CodexRepo.get_log(filename=...) et get_log() global."""

    def setUp(self) -> None:
        self._start_isolation()
        self.uid = "user_gitlog"
        self.cid = "chat_gitlog"
        self.repo = echo_codex_git.CodexRepo(self.uid, self.cid, "main")

    def tearDown(self) -> None:
        self._stop_isolation()

    def test_get_log_filters_only_blob_changes_and_excludes_unrelated_noop_and_deletions(self) -> None:
        c_v1 = self.repo.commit_file("doc.md", "# Doc v1\n", "Create doc v1")
        c_other1 = self.repo.commit_file("other.txt", "other 1\n", "Add other 1")
        c_v2 = self.repo.commit_file("doc.md", "# Doc v2\n", "Update doc v2")
        c_other2 = self.repo.commit_file("other.txt", "other 2\n", "Update other 2")
        c_noop = self.repo.commit_file("doc.md", "# Doc v2\n", "Re-save doc identical")
        del_res = self.repo.delete_file("doc.md", "Delete doc")
        self.assertIsNotNone(del_res)
        c_del = del_res[0]
        c_v3 = self.repo.commit_file("doc.md", "# Doc v3\n", "Recreate doc v3")

        all_commits = [c_v3, c_del, c_noop, c_other2, c_v2, c_other1, c_v1]
        self.assertTrue(all(isinstance(c, str) and len(c) == 40 for c in all_commits))

        # get_log("doc.md") ne doit retourner exactement que [v3, v2, v1] (HEAD -> ancien)
        doc_log = self.repo.get_log(filename="doc.md", limit=50)
        self.assertEqual([e["hash_full"] for e in doc_log], [c_v3, c_v2, c_v1])
        self.assertEqual([e["hash"] for e in doc_log], [c_v3[:12], c_v2[:12], c_v1[:12]])
        self.assertEqual(
            [e["message"] for e in doc_log],
            ["Recreate doc v3", "Update doc v2", "Create doc v1"],
        )

        # get_log() sans filename retourne tous les commits du dépôt (HEAD -> ancien)
        full_log = self.repo.get_log(limit=50)
        self.assertEqual([e["hash_full"] for e in full_log], all_commits)

        # Fichier inexistant -> liste vide
        self.assertEqual(self.repo.get_log(filename="missing.md", limit=50), [])

        # Limit respectée avec filtrage filename
        limited_doc_log = self.repo.get_log(filename="doc.md", limit=2)
        self.assertEqual([e["hash_full"] for e in limited_doc_log], [c_v3, c_v2])

    def test_get_log_unversioned_workspace_returns_empty(self) -> None:
        sandbox_repo = echo_codex_git.CodexRepo(self.uid, self.cid, "sandbox")
        sandbox_repo.commit_file("scratch.py", "print(1)\n", "Sandbox write")
        self.assertEqual(sandbox_repo.get_log(filename="scratch.py"), [])
        self.assertEqual(sandbox_repo.get_log(), [])


class TestCodexDownloadWithCommit(unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin):
    """Tests HTTP FastAPI pour GET /{chat_id}/download avec et sans paramètre commit."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module(_TEST_STORAGE_MOD)
        cls.router_mod = load_codex_router_module(cls.storage_mod, mod_name=_TEST_ROUTER_MOD)

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules(_TEST_ROUTER_MOD, _TEST_STORAGE_MOD)

    def setUp(self) -> None:
        self._start_isolation()
        self.uid = "user_dl"
        self.cid = "chat_dl"
        self.user = types.SimpleNamespace(id=self.uid, role="user", name="QA")
        echo_db_schema.ensure_db(
            echo_paths.get_echo_db_path(self.uid, self.cid),
            echo_db_schema.DB_KIND_SESSION,
        )
        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/echo/v1/codex")
        self.app.dependency_overrides[self.router_mod.get_verified_user] = lambda: self.user
        detach_patch = mock.patch.object(
            self.router_mod.Chats,
            "detach_files_from_chat",
            new=mock.AsyncMock(return_value=[]),
        )
        detach_patch.start()
        self.addCleanup(detach_patch.stop)

    def tearDown(self) -> None:
        self._stop_isolation()

    async def test_download_text_history_and_current_disk(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "main")
        text_v1 = "Ligne 1 — éà€ v1\n"
        text_v2 = "Ligne 1 — éà€ v2 (HEAD)\n"
        sha_v1 = repo.commit_file("notes.txt", text_v1, "Text v1")
        sha_v2 = repo.commit_file("notes.txt", text_v2, "Text v2")
        self.assertNotEqual(sha_v1, sha_v2)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            # SHA complet v1 -> octets exacts v1
            r_v1 = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "notes.txt", "commit": sha_v1},
            )
            self.assertEqual(r_v1.status_code, 200)
            self.assertEqual(r_v1.content, text_v1.encode("utf-8"))
            self.assertEqual(r_v1.headers.get("x-content-type-options"), "nosniff")
            self.assertIn('filename="notes.txt"', r_v1.headers.get("content-disposition", ""))

            # SHA court v1 -> octets exacts v1
            r_v1_short = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "notes.txt", "commit": sha_v1[:12]},
            )
            self.assertEqual(r_v1_short.status_code, 200)
            self.assertEqual(r_v1_short.content, text_v1.encode("utf-8"))

            # Sans commit -> fichier courant (v2) sur disque
            r_curr = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "notes.txt"},
            )
            self.assertEqual(r_curr.status_code, 200)
            self.assertEqual(r_curr.content, text_v2.encode("utf-8"))

    async def test_download_binary_png_history_and_current(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "main")
        png_v1 = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfev1"
        png_v2 = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfev2"
        sha_v1 = repo.commit_file("assets/logo.png", png_v1, "PNG v1", is_binary=True)
        repo.commit_file("assets/logo.png", png_v2, "PNG v2", is_binary=True)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_v1 = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "assets/logo.png", "commit": sha_v1},
            )
            self.assertEqual(r_v1.status_code, 200)
            self.assertEqual(r_v1.content, png_v1)
            self.assertTrue(r_v1.headers.get("content-type", "").startswith("image/png"))
            self.assertEqual(r_v1.headers.get("x-content-type-options"), "nosniff")
            self.assertIn('filename="logo.png"', r_v1.headers.get("content-disposition", ""))

            r_curr = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "assets/logo.png"},
            )
            self.assertEqual(r_curr.status_code, 200)
            self.assertEqual(r_curr.content, png_v2)

    async def test_download_xss_defense_html_and_svg_at_commit(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "main")
        html_bytes = b"<html><body><script>alert(1)</script></body></html>"
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(2)</script></svg>'
        sha_html = repo.commit_file("page.html", html_bytes.decode("utf-8"), "Commit HTML")
        sha_svg = repo.commit_file("vec.svg", svg_bytes.decode("utf-8"), "Commit SVG")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_html = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "page.html", "commit": sha_html},
            )
            self.assertEqual(r_html.status_code, 200)
            self.assertEqual(r_html.content, html_bytes)
            self.assertEqual(
                r_html.headers.get("content-type"),
                "application/octet-stream",
            )
            self.assertEqual(r_html.headers.get("x-content-type-options"), "nosniff")

            r_svg = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "vec.svg", "commit": sha_svg},
            )
            self.assertEqual(r_svg.status_code, 200)
            self.assertEqual(r_svg.content, svg_bytes)
            self.assertEqual(
                r_svg.headers.get("content-type"),
                "application/octet-stream",
            )
            self.assertEqual(r_svg.headers.get("x-content-type-options"), "nosniff")

    async def test_download_unversioned_workspace_with_commit_returns_400(self) -> None:
        sandbox_repo = echo_codex_git.CodexRepo(self.uid, self.cid, "sandbox")
        sandbox_repo.commit_file("tmp.txt", "hello", "Sandbox write")
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(files_dir, exist_ok=True)
        with open(os.path.join(files_dir, "f1_doc.txt"), "w", encoding="utf-8") as fp:
            fp.write("file content")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_sandbox = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "sandbox", "path": "tmp.txt", "commit": "abcdef123456"},
            )
            self.assertEqual(r_sandbox.status_code, 400)

            r_files = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "files", "path": "f1_doc.txt", "commit": "abcdef123456"},
            )
            self.assertEqual(r_files.status_code, 400)

            r_invalid = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "unknown_ws", "path": "tmp.txt", "commit": "abcdef123456"},
            )
            self.assertEqual(r_invalid.status_code, 400)

    async def test_download_missing_commit_or_absent_path_returns_404(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "main")
        sha_v1 = repo.commit_file("first.txt", "v1", "Init first")
        sha_v2 = repo.commit_file("second.txt", "v2", "Add second")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_bad_sha = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "first.txt", "commit": "deadbeef0000"},
            )
            self.assertEqual(r_bad_sha.status_code, 404)

            r_absent_at_commit = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "second.txt", "commit": sha_v1},
            )
            self.assertEqual(r_absent_at_commit.status_code, 404)

            # Vérification positive sur sha_v2 pour confirmer que second.txt existe bien ensuite
            r_ok_v2 = await client.get(
                f"/echo/v1/codex/{self.cid}/download",
                params={"workspace": "main", "path": "second.txt", "commit": sha_v2},
            )
            self.assertEqual(r_ok_v2.status_code, 200)
            self.assertEqual(r_ok_v2.content, b"v2")


if __name__ == "__main__":
    unittest.main()
