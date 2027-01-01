# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests fonctionnels réalistes E2E (sans mock MarkItDown ni mock CDN) :
1. Support Office Light & KISS (commit 0afdd458, v6.48.2)
2. ECHO Vendor Assets (working tree v6.49.0)
3. Sondes diagnostiques vérifiant empiriquement les anomalies relevées à l'audit.
"""

from __future__ import annotations

from contextlib import closing
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient

try:
    from docx import Document as DocxDocument
    from openpyxl import Workbook
    from pptx import Presentation
    from pptx.util import Inches
    _HAS_OFFICE_DEPS = True
except ImportError:
    DocxDocument = None  # type: ignore[assignment]
    Workbook = None  # type: ignore[assignment]
    Presentation = None  # type: ignore[assignment]
    Inches = None  # type: ignore[assignment]
    _HAS_OFFICE_DEPS = False

_HAS_PASSLIB = importlib.util.find_spec("passlib") is not None
_HAS_PYOTP = importlib.util.find_spec("pyotp") is not None

from _codex_test_helpers import (  # noqa: E402
    IsolatedCodexTestMixin,
    cleanup_loaded_modules,
    ensure_libs_sys_path,
    load_codex_router_module,
    load_echo_storage_module,
)

ensure_libs_sys_path()

import echo_assets  # noqa: E402
import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_ui  # noqa: E402

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)

# Miroir réel partagé sur la classe TestVendorAssetsFunctionalE2E pour éviter de re-télécharger 22 fichiers CDN à chaque test.
_RUN_NETWORK_E2E = os.environ.get("ECHO_RUN_NETWORK_E2E") == "1"
_SHARED_MIRROR_TMP: tempfile.TemporaryDirectory | None = None
_SHARED_MIRROR_DIR: Path | None = None
_SYNC_STDOUT_DATA: dict | None = None
_SYNC_RETURNCODE: int | None = None


def _build_real_docx(path: Path, title: str, body: str, table_rows: list[tuple[str, str]]) -> bytes:
    doc = DocxDocument()
    doc.add_heading(title, level=1)
    doc.add_paragraph(body)
    tbl = doc.add_table(rows=len(table_rows), cols=2)
    for r_idx, (c0, c1) in enumerate(table_rows):
        tbl.rows[r_idx].cells[0].text = c0
        tbl.rows[r_idx].cells[1].text = c1
    doc.save(str(path))
    return path.read_bytes()


def _build_real_xlsx(path: Path) -> bytes:
    wb = Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Synthèse"
    ws1.append(["Indicateur", "Valeur", "Statut"])
    ws1.append(["Débit", 4200, "Nominal"])
    ws1.append(["Erreur", 0, "OK"])

    ws2 = wb.create_sheet(title="Détails")
    ws2.append(["Module", "Version"])
    ws2.append(["echo_assets", "6.48.1.1"])
    wb.save(str(path))
    return path.read_bytes()


def _build_real_pptx(
    path: Path,
    *,
    slide1_title: str,
    slide1_subtitle: str,
    slide2_title: str,
    slide2_bullets: list[str],
    table_rows: list[tuple[str, str]],
) -> bytes:
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = slide1_title
    s1.placeholders[1].text = slide1_subtitle

    s2 = prs.slides.add_slide(prs.slide_layouts[1])
    s2.shapes.title.text = slide2_title
    tf = s2.placeholders[1].text_frame
    tf.text = slide2_bullets[0]
    for bullet in slide2_bullets[1:]:
        p = tf.add_paragraph()
        p.text = bullet

    tbl_shape = s2.shapes.add_table(
        len(table_rows), 2, Inches(1.0), Inches(4.2), Inches(6.0), Inches(1.5)
    )
    tbl = tbl_shape.table
    for r_idx, (c0, c1) in enumerate(table_rows):
        tbl.cell(r_idx, 0).text = c0
        tbl.cell(r_idx, 1).text = c1

    prs.save(str(path))
    return path.read_bytes()


def _build_assets_test_client() -> TestClient:
    router_path = (
        REPO_ROOT
        / "16-docker-echo-webui"
        / "backend"
        / "open_webui"
        / "echo"
        / "routers"
        / "assets.py"
    )
    pkg_owui = types.ModuleType("open_webui")
    pkg_echo = types.ModuleType("echo_server.echo")
    mod_runtime = types.ModuleType("echo_server.echo.runtime")
    mod_runtime.ensure_echo_sys_path = lambda: None

    with mock.patch.dict(
        sys.modules,
        {
            "open_webui": pkg_owui,
            "echo_server.echo": pkg_echo,
            "echo_server.echo.runtime": mod_runtime,
        },
    ):
        spec = importlib.util.spec_from_file_location("echo_e2e_assets_router", router_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

    app = FastAPI()
    app.include_router(mod.router, prefix="/echo/v1/assets")
    return TestClient(app)


# ==============================================================================
# VOLET 1 — SUPPORT OFFICE LIGHT & KISS (ZERO MOCK MARKITDOWN)
# ==============================================================================


@unittest.skipUnless(_HAS_OFFICE_DEPS, "python-docx/openpyxl/python-pptx absents sur l'hôte")
class TestOfficePreviewFunctionalE2E(unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin):
    """Tests fonctionnels réels avec python-docx, openpyxl, python-pptx et vrai MarkItDown."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_e2e_office_storage_mod")
        cls.router_mod = load_codex_router_module(
            cls.storage_mod, mod_name="echo_e2e_office_codex_router"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_e2e_office_codex_router", "echo_e2e_office_storage_mod")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=True)
        self.uid = "user_e2e_office"
        self.cid = "chat_e2e_office"
        self.user = types.SimpleNamespace(id=self.uid, role="user", name="QA E2E")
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

    async def test_real_docx_xlsx_pptx_main_file_preview_and_download(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        main_dir = Path(repo.repo_path)

        raw_docx = _build_real_docx(
            main_dir / "rapport.docx",
            title="Rapport Annuel ECHO",
            body="Évaluation budgétaire : 42 000 €",
            table_rows=[("Indicateur", "Valeur"), ("Latence", "120 ms")],
        )
        raw_xlsx = _build_real_xlsx(main_dir / "budget.xlsx")
        raw_pptx = _build_real_pptx(
            main_dir / "deck.pptx",
            slide1_title="Architecture ECHO",
            slide1_subtitle="Revue Technique v6.48",
            slide2_title="Métriques Clés",
            slide2_bullets=["Pipeline SSE déterministe", "Extraction MarkItDown locale"],
            table_rows=[("Service", "Port"), ("WebUI", "8080")],
        )

        expected = {
            "rapport.docx": (
                echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".docx"],
                raw_docx,
                ["Rapport Annuel ECHO", "Évaluation budgétaire : 42 000 €", "Latence", "120 ms"],
            ),
            "budget.xlsx": (
                echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".xlsx"],
                raw_xlsx,
                ["Synthèse", "Débit", "4200", "Détails", "echo\\_assets", "6.48.1.1"],
            ),
            "deck.pptx": (
                echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".pptx"],
                raw_pptx,
                ["Architecture ECHO", "Revue Technique v6.48", "Métriques Clés", "Pipeline SSE", "8080"],
            ),
        }

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            for fname, (mime_expected, raw_bytes, tokens) in expected.items():
                r_file = await client.get(
                    f"/echo/v1/codex/{self.cid}/file",
                    params={"workspace": "main", "path": fname},
                )
                self.assertEqual(r_file.status_code, 200, msg=fname)
                fjson = r_file.json()
                self.assertTrue(fjson["is_binary"], msg=fname)
                self.assertEqual(fjson["mime_type"], mime_expected, msg=fname)

                r_prev = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": fname},
                )
                self.assertEqual(r_prev.status_code, 200, msg=f"{fname}: {r_prev.text}")
                pjson = r_prev.json()
                self.assertFalse(pjson["truncated"], msg=fname)
                self.assertFalse(pjson["empty"], msg=fname)
                for tok in tokens:
                    self.assertIn(tok, pjson["markdown"], msg=f"{fname} missing {tok!r}")

                r_dl = await client.get(
                    f"/echo/v1/codex/{self.cid}/download",
                    params={"workspace": "main", "path": fname},
                )
                self.assertEqual(r_dl.status_code, 200, msg=fname)
                self.assertTrue(r_dl.headers.get("content-type", "").startswith(mime_expected), msg=fname)
                self.assertEqual(r_dl.content, raw_bytes, msg=fname)

    async def test_real_pptx_git_commit_history_v1_vs_v2(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "v1.pptx"
            p2 = Path(tmp) / "v2.pptx"
            raw_v1 = _build_real_pptx(
                p1,
                slide1_title="Version Un Alpha",
                slide1_subtitle="Premier Jalon",
                slide2_title="Détail V1",
                slide2_bullets=["Point Alpha Unique"],
                table_rows=[("Col", "Val"), ("R1", "111")],
            )
            raw_v2 = _build_real_pptx(
                p2,
                slide1_title="Version Deux Beta",
                slide1_subtitle="Second Jalon",
                slide2_title="Détail V2",
                slide2_bullets=["Point Beta Modifié"],
                table_rows=[("Col", "Val"), ("R2", "222")],
            )

        sha_v1 = repo.commit_file("deck.pptx", raw_v1.decode("latin-1"), "Commit V1", is_binary=True)
        sha_v2 = repo.commit_file("deck.pptx", raw_v2.decode("latin-1"), "Commit V2", is_binary=True)
        self.assertTrue(sha_v1)
        self.assertTrue(sha_v2)
        self.assertNotEqual(sha_v1, sha_v2)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r1 = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "deck.pptx", "commit": sha_v1},
            )
            r2 = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "deck.pptx", "commit": sha_v2},
            )

        self.assertEqual(r1.status_code, 200, msg=r1.text)
        self.assertEqual(r2.status_code, 200, msg=r2.text)
        md1 = r1.json()["markdown"]
        md2 = r2.json()["markdown"]
        self.assertIn("Version Un Alpha", md1)
        self.assertIn("Point Alpha Unique", md1)
        self.assertNotIn("Version Deux Beta", md1)
        self.assertIn("Version Deux Beta", md2)
        self.assertIn("Point Beta Modifié", md2)
        self.assertNotIn("Version Un Alpha", md2)

    async def test_real_docx_sandbox_and_files_uuid_no_temp_leak(self) -> None:
        sb_repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="sandbox")
        _build_real_docx(
            Path(sb_repo.repo_path) / "brouillon.docx",
            title="Note Sandbox",
            body="Contenu temporaire de travail.",
            table_rows=[("K", "V")],
        )

        files_dir = Path(echo_paths.get_echo_session_path(self.uid, self.cid, "files"))
        files_dir.mkdir(parents=True, exist_ok=True)
        fid = str(uuid.uuid4())
        disk_path = files_dir / fid
        _build_real_docx(
            disk_path,
            title="Pièce Jointe Uploadée",
            body="Contenu réel depuis workspace files.",
            table_rows=[("Fichier", "compte_rendu.docx")],
        )
        self.sm.save_resource(
            id=fid,
            name="compte_rendu.docx",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=str(disk_path),
        )

        temp_dir = Path(tempfile.gettempdir())
        before_docx = set(temp_dir.glob("*.docx"))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_sb = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "sandbox", "path": "brouillon.docx"},
            )
            r_sb_commit = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "sandbox", "path": "brouillon.docx", "commit": "HEAD"},
            )
            r_files = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "files", "path": fid},
            )

        after_docx = set(temp_dir.glob("*.docx"))
        self.assertEqual(before_docx, after_docx)

        self.assertEqual(r_sb.status_code, 200, msg=r_sb.text)
        self.assertIn("Note Sandbox", r_sb.json()["markdown"])
        self.assertEqual(r_sb_commit.status_code, 400)

        self.assertEqual(r_files.status_code, 200, msg=r_files.text)
        self.assertIn("Pièce Jointe Uploadée", r_files.json()["markdown"])
        self.assertIn("Contenu réel depuis workspace files.", r_files.json()["markdown"])

    async def test_real_office_errors_corrupt_oversize_unsupported_traversal(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        main_dir = Path(repo.repo_path)

        (main_dir / "corrupt.docx").write_bytes(
            b"PK\x03\x04\x14\x00\x00\x00\x08\x00corrupt_zip_payload\xff\xfe"
        )
        _build_real_docx(
            main_dir / "valide.docx",
            title="Valide",
            body="Taille > 100 octets",
            table_rows=[("A", "B")],
        )
        (main_dir / "notes.txt").write_text("hello", encoding="utf-8")
        (main_dir / "doc.pdf").write_bytes(b"%PDF-1.4")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_corrupt = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "corrupt.docx"},
            )
            with mock.patch.object(self.router_mod, "_CODEX_OFFICE_PREVIEW_MAX_BYTES", 100):
                r_big = await client.get(
                    f"/echo/v1/codex/{self.cid}/office-preview",
                    params={"workspace": "main", "path": "valide.docx"},
                )
            r_txt = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "notes.txt"},
            )
            r_pdf = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "doc.pdf"},
            )
            r_trav = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "../../etc/passwd.docx"},
            )

        self.assertEqual(r_corrupt.status_code, 422)
        self.assertEqual(r_big.status_code, 413)
        self.assertEqual(r_txt.status_code, 400)
        self.assertEqual(r_pdf.status_code, 400)
        self.assertEqual(r_trav.status_code, 400)

    # ---- Sondes diagnostiques Office ----

    async def test_non_regression_O1_is_text_mime_and_empty_docx_and_mime_field(self) -> None:
        docx_mime = echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".docx"]
        self.assertFalse(
            echo_constants.is_text_mime(docx_mime, ".docx"),
            "OOXML ZIP containers must never be treated as text MIME",
        )

        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        main_dir = Path(repo.repo_path)
        (main_dir / "vide.docx").write_bytes(b"")
        _build_real_docx(
            main_dir / "non_vide.docx",
            title="Non Vide",
            body="Contenu",
            table_rows=[("A", "B")],
        )

        # Vérifie aussi un .docx vide dans workspace="files"
        files_dir = Path(echo_paths.get_echo_session_path(self.uid, self.cid, "files"))
        files_dir.mkdir(parents=True, exist_ok=True)
        fid_empty = str(uuid.uuid4())
        empty_disk = files_dir / fid_empty
        empty_disk.write_bytes(b"")
        self.sm.save_resource(
            id=fid_empty,
            name="vide_files.docx",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=str(empty_disk),
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_empty = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "main", "path": "vide.docx"},
            )
            r_files_empty = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "files", "path": fid_empty},
            )
            r_full = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "main", "path": "non_vide.docx"},
            )

        self.assertEqual(r_empty.status_code, 200)
        self.assertTrue(r_empty.json()["is_binary"])
        self.assertEqual(r_empty.json()["mime_type"], docx_mime)

        self.assertEqual(r_files_empty.status_code, 200)
        self.assertTrue(r_files_empty.json()["is_binary"])
        self.assertEqual(r_files_empty.json()["mime_type"], docx_mime)

        self.assertEqual(r_full.status_code, 200)
        self.assertTrue(r_full.json()["is_binary"])
        self.assertEqual(r_full.json()["mime_type"], docx_mime)

    async def test_non_regression_O2_frontend_backend_contract_excludes_legacy_xls_and_templates(self) -> None:
        repo = echo_codex_git.CodexRepo(user_id=self.uid, chat_id=self.cid, workspace="main")
        main_dir = Path(repo.repo_path)
        (main_dir / "legacy.xls").write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1dummy-xls")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            rf = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "main", "path": "legacy.xls"},
            )
            rp = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "main", "path": "legacy.xls"},
            )

        self.assertEqual(rf.status_code, 200)
        self.assertIn("ms-excel", rf.json()["mime_type"] or "")
        self.assertEqual(rp.status_code, 400)

        codex_langs_ts = (
            REPO_ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "echo" / "codexLanguages.ts"
        ).read_text(encoding="utf-8")
        codex_tab_svelte = (
            REPO_ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "echo" / "EchoCodexTab.svelte"
        ).read_text(encoding="utf-8")

        self.assertIn("export const isConvertibleOfficeFile", codex_langs_ts)
        self.assertNotIn("mime.includes('ms-excel')", codex_langs_ts)
        self.assertNotIn("mime.includes('ms-word')", codex_langs_ts)
        self.assertIn("isConvertibleOfficeFile(ext, mime)", codex_tab_svelte)
        self.assertNotIn("mime.includes('ms-excel')", codex_tab_svelte)
        self.assertIn("resetOfficePreview()", codex_tab_svelte)

    async def test_non_regression_O3_files_workspace_dotted_display_name_uses_disk_ext(self) -> None:
        files_dir = Path(echo_paths.get_echo_session_path(self.uid, self.cid, "files"))
        files_dir.mkdir(parents=True, exist_ok=True)
        fid = f"{uuid.uuid4()}.xlsx"
        disk_path = files_dir / fid
        _build_real_xlsx(disk_path)
        self.sm.save_resource(
            id=fid,
            name="budget_v1.2",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=str(disk_path),
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            rf = await client.get(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "files", "path": fid},
            )
            rp = await client.get(
                f"/echo/v1/codex/{self.cid}/office-preview",
                params={"workspace": "files", "path": fid},
            )

        self.assertEqual(rf.status_code, 200)
        self.assertEqual(
            rf.json()["mime_type"],
            echo_constants.CONVERTIBLE_OFFICE_EXTENSIONS[".xlsx"],
        )
        self.assertEqual(rp.status_code, 200, msg=rp.text)
        self.assertIn("Synthèse", rp.json()["markdown"])
        self.assertIn("4200", rp.json()["markdown"])


# ==============================================================================
# VOLET 2 — ECHO VENDOR ASSETS (ZERO MOCK TELECHARGEMENT CDN)
# ==============================================================================


@unittest.skipUnless(
    _RUN_NETWORK_E2E,
    "CDN E2E skipped offline (set ECHO_RUN_NETWORK_E2E=1 to run)",
)
class TestVendorAssetsFunctionalE2E(unittest.TestCase):
    """Tests fonctionnels E2E avec vrai téléchargement CDN, vrais routeurs et portails."""

    @classmethod
    def setUpClass(cls) -> None:
        global _SHARED_MIRROR_TMP, _SHARED_MIRROR_DIR, _SYNC_STDOUT_DATA, _SYNC_RETURNCODE
        _SHARED_MIRROR_TMP = tempfile.TemporaryDirectory(prefix="echo_real_vendor_mirror_")
        _SHARED_MIRROR_DIR = Path(_SHARED_MIRROR_TMP.name)
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "14-owui-libs" / "echo_assets.py"),
                "--base-dir",
                str(_SHARED_MIRROR_DIR),
                "sync",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )
        _SYNC_RETURNCODE = proc.returncode
        _SYNC_STDOUT_DATA = json.loads(proc.stdout) if proc.stdout.strip() else {}

    @classmethod
    def tearDownClass(cls) -> None:
        global _SHARED_MIRROR_TMP, _SHARED_MIRROR_DIR, _SYNC_STDOUT_DATA, _SYNC_RETURNCODE
        if _SHARED_MIRROR_TMP is not None:
            _SHARED_MIRROR_TMP.cleanup()
            _SHARED_MIRROR_TMP = None
        _SHARED_MIRROR_DIR = None
        _SYNC_STDOUT_DATA = None
        _SYNC_RETURNCODE = None

    def setUp(self) -> None:
        echo_assets._FAILED_AT.clear()
        self.assertIsNotNone(_SHARED_MIRROR_DIR)
        self.mirror_dir = _SHARED_MIRROR_DIR
        assert self.mirror_dir is not None

    def tearDown(self) -> None:
        echo_assets._FAILED_AT.clear()

    def test_01_cli_sync_idempotence_status_prune_and_bootstrap_icons_css(self) -> None:
        self.assertEqual(_SYNC_RETURNCODE, 0)
        assert _SYNC_STDOUT_DATA is not None
        self.assertEqual(_SYNC_STDOUT_DATA.get("total"), 22)
        self.assertEqual(_SYNC_STDOUT_DATA.get("downloaded"), 22)
        self.assertEqual(_SYNC_STDOUT_DATA.get("failed"), [])

        for relpath in echo_assets._ALLOWED_FILES_BY_RELPATH:
            f = self.mirror_dir.joinpath(*relpath.split("/"))
            self.assertTrue(f.is_file(), msg=f"Manquant: {relpath}")
            self.assertGreater(f.stat().st_size, 100, msg=f"Trop petit: {relpath}")

        bi_css = (
            self.mirror_dir / "bootstrap-icons" / "1.10.5" / "font" / "bootstrap-icons.css"
        ).read_text(encoding="utf-8", errors="replace")
        self.assertIn("./fonts/bootstrap-icons.woff2", bi_css)
        self.assertTrue(
            (
                self.mirror_dir
                / "bootstrap-icons"
                / "1.10.5"
                / "font"
                / "fonts"
                / "bootstrap-icons.woff2"
            ).is_file()
        )

        # Deuxième sync -> 0 téléchargement, 22 skipped
        proc_sync2 = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "14-owui-libs" / "echo_assets.py"),
                "--base-dir",
                str(self.mirror_dir),
                "sync",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        self.assertEqual(proc_sync2.returncode, 0)
        d2 = json.loads(proc_sync2.stdout)
        self.assertEqual(d2["downloaded"], 0)
        self.assertEqual(d2["skipped"], 22)
        self.assertEqual(d2["failed"], [])

        # Status -> missing == 0, present == 22
        proc_status = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "14-owui-libs" / "echo_assets.py"),
                "--base-dir",
                str(self.mirror_dir),
                "status",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(proc_status.returncode, 0)
        st = json.loads(proc_status.stdout)
        self.assertEqual(st["present_files"], 22)
        self.assertEqual(st["missing_files"], [])
        self.assertEqual(st["total_files"], 22)

        # Prune d'un orphelin sur copie temporaire dédiée (pour ne pas toucher aux 22)
        orphan = self.mirror_dir / "mermaid" / "10.0.0" / "mermaid.min.js"
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_bytes(b"/* orphan */")

        proc_prune = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "14-owui-libs" / "echo_assets.py"),
                "--base-dir",
                str(self.mirror_dir),
                "prune",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(proc_prune.returncode, 0)
        pr = json.loads(proc_prune.stdout)
        self.assertEqual(pr["pruned"], ["mermaid/10.0.0/mermaid.min.js"])
        self.assertFalse(orphan.exists())
        self.assertFalse((self.mirror_dir / "mermaid" / "10.0.0").exists())

    def test_02_fastapi_router_serves_all_22_real_files_and_404_security(self) -> None:
        client = _build_assets_test_client()
        with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir)}):
            for relpath, spec in echo_assets._ALLOWED_FILES_BY_RELPATH.items():
                resp = client.get(f"/echo/v1/assets/{relpath}")
                self.assertEqual(resp.status_code, 200, msg=relpath)
                ct = resp.headers.get("content-type", "")
                self.assertTrue(
                    ct.startswith(spec.media_type),
                    msg=f"{relpath}: expected {spec.media_type}, got {ct}",
                )
                self.assertEqual(
                    resp.headers.get("cache-control"),
                    "public, max-age=31536000, immutable",
                    msg=relpath,
                )
                self.assertEqual(
                    resp.headers.get("x-content-type-options"),
                    "nosniff",
                    msg=relpath,
                )
                disk_bytes = self.mirror_dir.joinpath(*relpath.split("/")).read_bytes()
                self.assertEqual(resp.content, disk_bytes, msg=relpath)

            self.assertEqual(client.get("/echo/v1/assets/inconnu/foo.js").status_code, 404)
            self.assertEqual(
                client.get("/echo/v1/assets/%2e%2e/%2e%2e/etc/passwd").status_code,
                404,
            )

    def test_03_all_9_visual_engines_rewrite_and_http_200_local_first(self) -> None:
        client = _build_assets_test_client()
        engines_payloads = {
            "mermaid": "graph TD; A-->B;",
            "markmap": "# Root\n## Child",
            "echarts": '{"series":[{"type":"bar","data":[1,2,3]}]}',
            "map": '{"center":[2.35,48.85],"zoom":10}',
            "chem": "CCO",
            "science": '{"data":[{"x":[1,2],"y":[3,4]}]}',
            "bio": "HEADER TEST\nEND",
            "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><circle cx="5" cy="5" r="4"/></svg>',
            "html": "<div>Hello ECHO</div>",
        }
        cdn_hosts = (
            "cdn.jsdelivr.net",
            "unpkg.com",
            "cdn.plot.ly",
            "3dmol.org",
            "cdnjs.cloudflare.com",
            "fonts.googleapis.com",
        )

        with mock.patch.dict(
            os.environ,
            {
                "ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir),
                "ECHO_ASSETS_MODE": "local_first",
            },
        ):
            for engine, raw_payload in engines_payloads.items():
                resp = echo_ui.EchoUI.build_rich_view_html(engine, raw_payload)
                html_raw = resp.body.decode("utf-8") if hasattr(resp, "body") else str(resp)

                # Réécriture exacte FullHeightIframe.svelte + browser_api.py
                html_iframe = html_raw.replace(
                    "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/",
                    "http://testserver/echo/v1/assets/",
                )
                html_browser = html_raw.replace(
                    "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/",
                    "http://echo-webui:8080/echo/v1/assets/",
                )

                self.assertNotIn("__ECHO_ASSETS_ORIGIN__", html_iframe, msg=engine)
                self.assertNotIn("__ECHO_ASSETS_ORIGIN__", html_browser, msg=engine)

                soup = BeautifulSoup(html_iframe, "html.parser")
                urls_found: list[str] = []
                for tag in soup.find_all("script", src=True):
                    src = tag["src"]
                    for h in cdn_hosts:
                        self.assertNotIn(h, src, msg=f"{engine} script src={src}")
                    if src.startswith("http://testserver/echo/v1/assets/"):
                        urls_found.append(src[len("http://testserver"):])

                for tag in soup.find_all("link", href=True):
                    href = tag["href"]
                    for h in cdn_hosts:
                        self.assertNotIn(h, href, msg=f"{engine} link href={href}")
                    if href.startswith("http://testserver/echo/v1/assets/"):
                        urls_found.append(href[len("http://testserver"):])

                if engine != "html":
                    self.assertTrue(len(urls_found) >= 1, msg=f"{engine} sans assets locaux")
                for url_path in urls_found:
                    r_asset = client.get(url_path)
                    self.assertEqual(r_asset.status_code, 200, msg=f"{engine} -> {url_path}")

    @unittest.skipUnless(_HAS_PASSLIB, "passlib absent sur l'hôte")
    def test_04_portal_admin_manager_real_flask_e2e(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            users_root = tmp_root / "users"
            users_root.mkdir()
            empty_dir = tmp_root / "empty_mirror"
            empty_dir.mkdir()

            script = r"""
import json, os, re, sys
from pathlib import Path
from unittest import mock

import core.config as cfg
import core.security
import routes.routes

cfg.ECHO_USERS_ROOT = os.environ["TEST_USERS_ROOT"]
cfg.WEBUI_DB_PATH = os.path.join(os.environ["TEST_TMP"], "missing_webui.db")
cfg.BACKUP_DIR = os.path.join(os.environ["TEST_TMP"], "backups")
cfg.TMP_UPLOADS_DIR = os.path.join(os.environ["TEST_TMP"], "tmp_up")
cfg.UPLOADS_DIR = os.path.join(os.environ["TEST_TMP"], "up")
cfg.OWUI_DATA_ROOT = os.environ["TEST_TMP"]
os.makedirs(cfg.BACKUP_DIR, exist_ok=True)
os.makedirs(cfg.TMP_UPLOADS_DIR, exist_ok=True)
os.makedirs(cfg.UPLOADS_DIR, exist_ok=True)

routes_mod = sys.modules["routes.routes"]
routes_mod.ECHO_USERS_ROOT = cfg.ECHO_USERS_ROOT
routes_mod.WEBUI_DB_PATH = cfg.WEBUI_DB_PATH
routes_mod.BACKUP_DIR = cfg.BACKUP_DIR
routes_mod.TMP_UPLOADS_DIR = cfg.TMP_UPLOADS_DIR
routes_mod.UPLOADS_DIR = cfg.UPLOADS_DIR
routes_mod.OWUI_DATA_ROOT = cfg.OWUI_DATA_ROOT

client = cfg.app.test_client()
r_login = client.get("/")
assert r_login.status_code == 200, r_login.status_code
login_html = r_login.get_data(as_text=True)

with client.session_transaction() as sess:
    sess["logged_in"] = True
    sess["username"] = "admin@echo.local"

r_dash = client.get("/")
assert r_dash.status_code == 200, r_dash.status_code
dash_html = r_dash.get_data(as_text=True)

asset_urls = sorted(set(re.findall(r'/vendor-assets/[^"\'\s<>]+', login_html + "\n" + dash_html)))
assert asset_urls, "No /vendor-assets URLs found"

fetched = {}
for u in asset_urls:
    resp = client.get(u)
    fetched[u] = {
        "status": resp.status_code,
        "ct": resp.headers.get("Content-Type", ""),
        "cc": resp.headers.get("Cache-Control", ""),
        "len": len(resp.data),
    }

# Vérifie résolution relative de ./fonts/bootstrap-icons.woff2 depuis le CSS
woff2_resp = client.get("/vendor-assets/bootstrap-icons/1.10.5/font/fonts/bootstrap-icons.woff2")
trav_resp = client.get("/vendor-assets/..%2F..%2Fetc/passwd")

# Test fallback 302 sans écriture disque sur miroir vide
with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": os.environ["TEST_EMPTY_MIRROR"]}):
    r_302 = client.get("/vendor-assets/bootstrap/5.3.0/bootstrap.min.css", follow_redirects=False)

print(json.dumps({
    "login_has_cdn": ("cdn.jsdelivr.net" in login_html or "fonts.googleapis.com" in login_html),
    "dash_has_cdn": ("cdn.jsdelivr.net" in dash_html or "fonts.googleapis.com" in dash_html),
    "fetched": fetched,
    "woff2_status": woff2_resp.status_code,
    "woff2_ct": woff2_resp.headers.get("Content-Type", ""),
    "trav_status": trav_resp.status_code,
    "fallback_302_status": r_302.status_code,
    "fallback_302_loc": r_302.headers.get("Location", ""),
    "fallback_302_cc": r_302.headers.get("Cache-Control", ""),
    "empty_mirror_files": [p.name for p in Path(os.environ["TEST_EMPTY_MIRROR"]).rglob("*")],
}))
"""
            env = dict(os.environ)
            env.update(
                {
                    "ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir),
                    "ECHO_ASSETS_MODE": "local_first",
                    "TEST_USERS_ROOT": str(users_root),
                    "TEST_TMP": str(tmp_root),
                    "TEST_EMPTY_MIRROR": str(empty_dir),
                }
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(REPO_ROOT / "20-docker-admin-manager"),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertFalse(data["login_has_cdn"])
            self.assertFalse(data["dash_has_cdn"])
            for u, info in data["fetched"].items():
                self.assertEqual(info["status"], 200, msg=u)
                self.assertEqual(info["cc"], "public, max-age=31536000, immutable", msg=u)
                self.assertGreater(info["len"], 100, msg=u)
            self.assertEqual(data["woff2_status"], 200)
            self.assertIn("woff2", data["woff2_ct"])
            self.assertEqual(data["trav_status"], 404)
            self.assertEqual(data["fallback_302_status"], 302)
            self.assertIn("cdn.jsdelivr.net", data["fallback_302_loc"])
            self.assertEqual(data["empty_mirror_files"], [])

    @unittest.skipUnless(_HAS_PASSLIB, "passlib absent sur l'hôte")
    def test_05_portal_user_manager_real_flask_e2e(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            auth_db = tmp_root / "auth.db"
            webui_db = tmp_root / "webui.db"
            users_root = tmp_root / "users"
            users_root.mkdir()
            empty_dir = tmp_root / "empty_mirror"
            empty_dir.mkdir()

            with closing(sqlite3.connect(auth_db)) as conn:
                conn.execute(
                    "CREATE TABLE users (email TEXT PRIMARY KEY, name TEXT, gender TEXT, "
                    "totp_secret TEXT, must_enroll INTEGER, last_enrollment INTEGER)"
                )
                conn.execute(
                    "INSERT INTO users VALUES ('alice@echo.local', 'Alice', 'F', NULL, 0, 0)"
                )
                conn.commit()
            with closing(sqlite3.connect(webui_db)) as conn:
                conn.execute("CREATE TABLE user (id TEXT PRIMARY KEY, name TEXT, role TEXT, email TEXT)")
                conn.execute("INSERT INTO user VALUES ('u1', 'Alice', 'user', 'alice@echo.local')")
                conn.execute("CREATE TABLE chat (id TEXT PRIMARY KEY, user_id TEXT)")
                conn.commit()

            script = r"""
import json, os, re, sys
from pathlib import Path
from unittest import mock

import core.config as cfg
import core.security
import routes.routes

cfg.AUTH_DB_PATH = os.environ["TEST_AUTH_DB"]
cfg.WEBUI_DB_PATH = os.environ["TEST_WEBUI_DB"]
cfg.ECHO_USERS_ROOT = os.environ["TEST_USERS_ROOT"]
cfg.AUTH_SETTINGS_PATH = os.path.join(os.environ["TEST_TMP"], "auth-settings.json")

sec_mod = sys.modules["core.security"]
sec_mod.AUTH_DB_PATH = cfg.AUTH_DB_PATH
sec_mod.WEBUI_DB_PATH = cfg.WEBUI_DB_PATH

routes_mod = sys.modules["routes.routes"]
routes_mod.AUTH_DB_PATH = cfg.AUTH_DB_PATH
routes_mod.WEBUI_DB_PATH = cfg.WEBUI_DB_PATH
routes_mod.ECHO_USERS_ROOT = cfg.ECHO_USERS_ROOT

headers = {
    "X-Echo-Sso-Secret": os.environ["ECHO_SSO_SECRET"],
    "X-Webui-User": "alice@echo.local",
}
client = cfg.app.test_client()
r_no_sso = client.get("/vendor-assets/bootstrap/5.3.0/bootstrap.min.css")
r_dash = client.get("/", headers=headers)
assert r_dash.status_code == 200, f"{r_dash.status_code}: {r_dash.get_data(as_text=True)}"
dash_html = r_dash.get_data(as_text=True)

asset_urls = sorted(set(re.findall(r'/vendor-assets/[^"\'\s<>]+', dash_html)))
assert asset_urls
fetched = {}
for u in asset_urls:
    resp = client.get(u, headers=headers)
    fetched[u] = {
        "status": resp.status_code,
        "cc": resp.headers.get("Cache-Control", ""),
        "len": len(resp.data),
    }

woff2_resp = client.get(
    "/vendor-assets/bootstrap-icons/1.10.5/font/fonts/bootstrap-icons.woff2",
    headers=headers,
)
trav_resp = client.get("/vendor-assets/..%2Fetc/passwd", headers=headers)

with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": os.environ["TEST_EMPTY_MIRROR"]}):
    r_302 = client.get(
        "/vendor-assets/bootstrap/5.3.0/bootstrap.min.css",
        headers=headers,
        follow_redirects=False,
    )

print(json.dumps({
    "no_sso_status": r_no_sso.status_code,
    "dash_has_cdn": ("cdn.jsdelivr.net" in dash_html or "fonts.googleapis.com" in dash_html),
    "fetched": fetched,
    "woff2_status": woff2_resp.status_code,
    "trav_status": trav_resp.status_code,
    "fallback_302_status": r_302.status_code,
    "fallback_302_cc": r_302.headers.get("Cache-Control", ""),
    "empty_mirror_files": [p.name for p in Path(os.environ["TEST_EMPTY_MIRROR"]).rglob("*")],
}))
"""
            env = dict(os.environ)
            env.update(
                {
                    "ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir),
                    "ECHO_ASSETS_MODE": "local_first",
                    "ECHO_SSO_SECRET": "test-sso-secret-e2e",
                    "TEST_AUTH_DB": str(auth_db),
                    "TEST_WEBUI_DB": str(webui_db),
                    "TEST_USERS_ROOT": str(users_root),
                    "TEST_TMP": str(tmp_root),
                    "TEST_EMPTY_MIRROR": str(empty_dir),
                }
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(REPO_ROOT / "27-docker-user-manager"),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertEqual(data["no_sso_status"], 200)
            self.assertFalse(data["dash_has_cdn"])
            for u, info in data["fetched"].items():
                self.assertEqual(info["status"], 200, msg=u)
                self.assertEqual(info["cc"], "public, max-age=31536000, immutable", msg=u)
                self.assertGreater(info["len"], 100, msg=u)
            self.assertEqual(data["woff2_status"], 200)
            self.assertEqual(data["trav_status"], 404)
            self.assertEqual(data["fallback_302_status"], 302)
            self.assertEqual(data["empty_mirror_files"], [])

    @unittest.skipUnless(_HAS_PYOTP, "pyotp absent sur l'hôte")
    def test_06_portal_auth_manager_real_fastapi_e2e(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            auth_db = tmp_root / "auth.db"
            empty_dir = tmp_root / "empty_mirror"
            empty_dir.mkdir()

            script = r"""
import json, os, re
from pathlib import Path
from unittest import mock
from fastapi.testclient import TestClient

import auth_server

auth_server.DB_PATH = os.environ["TEST_AUTH_DB"]
auth_server.SETTINGS_PATH = os.path.join(os.environ["TEST_TMP"], "auth-settings.json")
auth_server.init_db()

client = TestClient(auth_server.app)
r_login = client.get("/login")
assert r_login.status_code == 200, f"{r_login.status_code}: {r_login.text}"
login_html = r_login.text

font_urls = sorted(set(re.findall(r'/vendor-assets/[^"\'\s<>)]+', login_html)))
assert len(font_urls) == 4, font_urls

fetched = {}
for u in font_urls:
    resp = client.get(u)
    fetched[u] = {
        "status": resp.status_code,
        "ct": resp.headers.get("content-type", ""),
        "cc": resp.headers.get("cache-control", ""),
        "len": len(resp.content),
    }

trav_resp = client.get("/vendor-assets/%2e%2e/%2e%2e/etc/passwd")

with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": os.environ["TEST_EMPTY_MIRROR"]}):
    r_302 = client.get(
        "/vendor-assets/fontsource-inter/5.0.16/inter-latin-400-normal.woff2",
        follow_redirects=False,
    )

print(json.dumps({
    "has_google_fonts": ("fonts.googleapis.com" in login_html),
    "font_face_count": login_html.count("@font-face"),
    "fetched": fetched,
    "trav_status": trav_resp.status_code,
    "fallback_302_status": r_302.status_code,
    "fallback_302_cc": r_302.headers.get("cache-control", ""),
    "empty_mirror_files": [p.name for p in Path(os.environ["TEST_EMPTY_MIRROR"]).rglob("*")],
}))
"""
            env = dict(os.environ)
            env.update(
                {
                    "ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir),
                    "ECHO_ASSETS_MODE": "local_first",
                    "AUTH_DB_PATH": str(auth_db),
                    "TEST_AUTH_DB": str(auth_db),
                    "TEST_TMP": str(tmp_root),
                    "TEST_EMPTY_MIRROR": str(empty_dir),
                }
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(REPO_ROOT / "24-docker-echo-auth-manager"),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertFalse(data["has_google_fonts"])
            self.assertEqual(data["font_face_count"], 4)
            for u, info in data["fetched"].items():
                self.assertEqual(info["status"], 200, msg=u)
                self.assertIn("woff2", info["ct"], msg=u)
                self.assertEqual(info["cc"], "public, max-age=31536000, immutable", msg=u)
                self.assertGreater(info["len"], 100, msg=u)
            self.assertEqual(data["trav_status"], 404)
            self.assertEqual(data["fallback_302_status"], 302)
            self.assertEqual(data["fallback_302_cc"], "no-store")
            self.assertEqual(data["empty_mirror_files"], [])

    # ---- Non-régression Vendor Assets (V1..V6) ----

    def test_non_regression_V1_cdn_fallback_bootstrap_ready_queue_in_portals(self) -> None:
        """Prouve via Node.js que onBootstrapReady() diffère sans erreur puis exécute après onload()."""
        _, bs_loader_js = echo_assets.render_asset_tags(
            ["bootstrap_js"], local_prefix="/vendor-assets", mode="cdn_fallback"
        )
        admin_tpl = (REPO_ROOT / "20-docker-admin-manager" / "templates" / "templates.py").read_text(
            encoding="utf-8"
        )
        user_tpl = (REPO_ROOT / "27-docker-user-manager" / "templates" / "templates.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("function onBootstrapReady", admin_tpl)
        self.assertIn("function onBootstrapReady", user_tpl)

        loader_body = re.sub(r"^<script>|</script>$", "", bs_loader_js)
        node_probe = f"""
const vm = require('vm');
const pendingScripts = [];
let tabShowCount = 0;
let tooltipCount = 0;
const dummyEl = {{
    style: {{}},
    classList: {{ add() {{}}, remove() {{}} }},
    addEventListener() {{}},
    querySelectorAll() {{ return []; }},
    querySelector() {{ return null; }},
}};
const sandbox = {{
    console: console,
    setTimeout: setTimeout,
    document: {{
        head: {{ appendChild(node) {{ pendingScripts.push(node); }} }},
        documentElement: {{ appendChild(node) {{ pendingScripts.push(node); }} }},
        createElement(tag) {{ return {{ src: '', async: true, onload: null, onerror: null }}; }},
        querySelectorAll(sel) {{
            if (sel.includes('data-bs-toggle')) return [dummyEl];
            return [];
        }},
        querySelector(sel) {{
            if (sel.includes('data-bs-target')) return dummyEl;
            return null;
        }},
    }},
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
// 1. Exécution du loader cdn_fallback généré par echo_assets (scripts non encore chargés)
vm.runInContext({json.dumps(loader_body)}, sandbox);

// 2. Définition de onBootstrapReady telle que dans les templates admin-manager & user-manager
vm.runInContext(`
function onBootstrapReady(fn) {{
    if (typeof bootstrap !== 'undefined') {{ fn(); }}
    else if (typeof window.__echoOnVendorReady === 'function') {{ window.__echoOnVendorReady(fn); }}
}}
onBootstrapReady(function() {{
    var t = [].slice.call(document.querySelectorAll('[data-bs-toggle="tooltip"]'));
    t.map(function(e) {{ return new bootstrap.Tooltip(e); }});
}});
onBootstrapReady(function() {{
    var tabTrigger = document.querySelector('button[data-bs-target="#tab-security"]');
    if (tabTrigger) new bootstrap.Tab(tabTrigger).show();
}});
`, sandbox);

const readyBeforeLoad = sandbox.__ECHO_VENDOR_READY__;
const countBeforeLoad = {{ tabShowCount, tooltipCount }};

// 3. Simulation de la fin du chargement asynchrone du script Bootstrap
sandbox.bootstrap = {{
    Tooltip: function() {{ tooltipCount++; }},
    Tab: function() {{ return {{ show() {{ tabShowCount++; }} }}; }},
}};
while (pendingScripts.length > 0) {{
    const node = pendingScripts.shift();
    if (typeof node.onload === 'function') node.onload();
}}

console.log(JSON.stringify({{
    readyBeforeLoad,
    readyAfterLoad: sandbox.__ECHO_VENDOR_READY__,
    countBeforeLoad,
    tabShowCount,
    tooltipCount,
}}));
"""
        proc = subprocess.run(
            ["node", "-e", node_probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        res = json.loads(proc.stdout.strip())
        self.assertFalse(res["readyBeforeLoad"])
        self.assertTrue(res["readyAfterLoad"])
        self.assertEqual(res["countBeforeLoad"], {"tabShowCount": 0, "tooltipCount": 0})
        self.assertEqual(res["tabShowCount"], 1)
        self.assertEqual(res["tooltipCount"], 1)

    def test_non_regression_V2_echarts_waits_for_vendor_ready_in_cdn_fallback(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir), "ECHO_ASSETS_MODE": "cdn_fallback"},
        ):
            resp = echo_ui.EchoUI.build_rich_view_html(
                "echarts", '{"series":[{"type":"bar","data":[1]}]}'
            )
            html_doc = resp.body.decode("utf-8") if hasattr(resp, "body") else str(resp)

        self.assertIn("echarts@5.6.0/dist/echarts.min.js", html_doc)
        self.assertIn("echarts-gl@2.1.0/dist/echarts-gl.min.js", html_doc)
        self.assertIn("window.__ECHO_VENDOR_READY__ !== false", html_doc)

    @unittest.skipUnless(_HAS_PASSLIB and _HAS_PYOTP, "passlib/pyotp absents sur l'hôte")
    def test_non_regression_V3_local_only_enforces_404_no_egress_and_skips_bootstrap_sync(self) -> None:
        client = _build_assets_test_client()
        with tempfile.TemporaryDirectory() as empty_tmp:
            with mock.patch.dict(
                os.environ,
                {"ECHO_VENDOR_ASSETS_DIR": empty_tmp, "ECHO_ASSETS_MODE": "local_only"},
            ):
                with mock.patch("echo_assets.ensure_asset_file") as spy_ensure:
                    r_asset = client.get(
                        "/echo/v1/assets/mermaid/11.17.2/mermaid.min.js",
                        follow_redirects=False,
                    )
                    self.assertEqual(spy_ensure.call_count, 0)
                    self.assertEqual(r_asset.status_code, 404)
                    self.assertEqual(r_asset.headers.get("cache-control"), "no-store")

            # Test bootstrap._sync_vendor_assets_background en local_only et cdn_only
            bootstrap_path = (
                REPO_ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "bootstrap.py"
            )
            stub_mods: dict[str, types.ModuleType] = {}
            for name in (
                "sqlalchemy",
                "open_webui",
                "echo_server.echo",
                "echo_server.echo.identity_bridge",
                "echo_server.echo.runtime",
                "open_webui.internal",
                "open_webui.internal.db",
                "open_webui.models",
                "open_webui.models.access_grants",
                "open_webui.models.auths",
                "open_webui.models.config",
                "open_webui.models.functions",
                "open_webui.models.models",
                "open_webui.models.tools",
                "open_webui.models.users",
                "open_webui.utils",
                "echo_server.auth",
                "open_webui.utils.tools",
            ):
                stub_mods[name] = types.ModuleType(name)
            stub_mods["sqlalchemy"].text = lambda s: s  # type: ignore[attr-defined]
            stub_mods["echo_server.echo.identity_bridge"].ensure_user_default_avatar = lambda *a, **kw: None  # type: ignore[attr-defined]
            stub_mods["echo_server.echo.identity_bridge"].get_default_user_avatar_data_uri = lambda *a, **kw: ""  # type: ignore[attr-defined]
            stub_rt = stub_mods["echo_server.echo.runtime"]
            stub_rt.FUNCTION_SUBDIRS = ()  # type: ignore[attr-defined]
            stub_rt.TOOLS_SUBDIR = "tools"  # type: ignore[attr-defined]
            stub_rt.ensure_echo_sys_path = lambda: None  # type: ignore[attr-defined]
            stub_rt.get_echo_plugin_root = lambda: Path(".")  # type: ignore[attr-defined]
            stub_rt.load_echo_function_from_disk = lambda *a, **kw: None  # type: ignore[attr-defined]
            stub_rt.load_echo_tool_from_disk = lambda *a, **kw: None  # type: ignore[attr-defined]
            stub_mods["open_webui.internal.db"].async_engine = None  # type: ignore[attr-defined]
            stub_mods["open_webui.models.access_grants"].AccessGrants = object  # type: ignore[attr-defined]
            stub_mods["open_webui.models.auths"].Auths = object  # type: ignore[attr-defined]
            stub_mods["open_webui.models.config"].Config = object  # type: ignore[attr-defined]
            for attr in ("FunctionForm", "FunctionMeta", "Functions"):
                setattr(stub_mods["open_webui.models.functions"], attr, object)
            for attr in ("ModelMeta", "ModelModel", "ModelParams", "Models"):
                setattr(stub_mods["open_webui.models.models"], attr, object)
            for attr in ("ToolForm", "ToolMeta", "Tools"):
                setattr(stub_mods["open_webui.models.tools"], attr, object)
            stub_mods["open_webui.models.users"].Users = object  # type: ignore[attr-defined]
            stub_mods["echo_server.auth"].get_password_hash = lambda *a, **kw: ""  # type: ignore[attr-defined]
            stub_mods["open_webui.utils.tools"].get_tool_specs = lambda *a, **kw: []  # type: ignore[attr-defined]

            with mock.patch.dict(sys.modules, stub_mods):
                spec = importlib.util.spec_from_file_location("echo_e2e_bootstrap_mod", bootstrap_path)
                assert spec and spec.loader
                bs_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(bs_mod)

            import asyncio
            for mode in ("local_only", "cdn_only"):
                with mock.patch.dict(os.environ, {"ECHO_ASSETS_MODE": mode}):
                    with mock.patch("echo_assets.sync_vendor_assets") as spy_sync:
                        asyncio.run(bs_mod._sync_vendor_assets_background())
                    self.assertEqual(spy_sync.call_count, 0, msg=mode)

            # Test local_only sur auth-manager, admin-manager et user-manager
            with tempfile.TemporaryDirectory() as portal_tmp:
                env_lo = dict(os.environ)
                env_lo.update(
                    {
                        "ECHO_VENDOR_ASSETS_DIR": empty_tmp,
                        "ECHO_ASSETS_MODE": "local_only",
                        "AUTH_DB_PATH": str(Path(portal_tmp) / "auth.db"),
                        "TEST_AUTH_DB": str(Path(portal_tmp) / "auth.db"),
                        "TEST_TMP": portal_tmp,
                    }
                )
                p_auth = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import os; from fastapi.testclient import TestClient; import auth_server; "
                        "auth_server.DB_PATH = os.environ['TEST_AUTH_DB']; auth_server.init_db(); "
                        "c = TestClient(auth_server.app); "
                        "r = c.get('/vendor-assets/fontsource-inter/5.0.16/inter-latin-400-normal.woff2', follow_redirects=False); "
                        "print(r.status_code, r.headers.get('cache-control'))",
                    ],
                    cwd=str(REPO_ROOT / "24-docker-echo-auth-manager"),
                    env=env_lo,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_auth.returncode, 0, msg=p_auth.stderr)
                self.assertEqual(p_auth.stdout.strip().splitlines()[-1], "404 no-store")

                p_admin = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import core.config as cfg, routes.routes; "
                        "r = cfg.app.test_client().get('/vendor-assets/bootstrap/5.3.0/bootstrap.min.css', follow_redirects=False); "
                        "print(r.status_code)",
                    ],
                    cwd=str(REPO_ROOT / "20-docker-admin-manager"),
                    env=env_lo,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_admin.returncode, 0, msg=p_admin.stderr)
                self.assertEqual(p_admin.stdout.strip().splitlines()[-1], "404")

                p_user = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import core.config as cfg, core.security, routes.routes; "
                        "r = cfg.app.test_client().get('/vendor-assets/bootstrap/5.3.0/bootstrap.min.css', follow_redirects=False); "
                        "print(r.status_code)",
                    ],
                    cwd=str(REPO_ROOT / "27-docker-user-manager"),
                    env=env_lo,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_user.returncode, 0, msg=p_user.stderr)
                self.assertEqual(p_user.stdout.strip().splitlines()[-1], "404")

    def test_non_regression_V4_cors_header_for_opaque_iframe(self) -> None:
        client = _build_assets_test_client()
        with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir)}):
            r = client.get(
                "/echo/v1/assets/maplibre-gl/4.7.1/maplibre-gl.css",
                headers={"Origin": "null"},
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("access-control-allow-origin"), "*")

    def test_non_regression_V5_inter_font_cdn_fallback_has_dual_src(self) -> None:
        css = echo_assets.render_inter_font_css(
            local_prefix="/vendor-assets", mode="cdn_fallback", base_dir=self.mirror_dir
        )
        self.assertEqual(css.count("@font-face"), 4)
        self.assertIn("cdn.jsdelivr.net/npm/@fontsource/inter@5.0.16", css)
        self.assertIn("/vendor-assets/fontsource-inter/5.0.16/inter-latin-400-normal.woff2", css)

    @unittest.skipUnless(_HAS_PASSLIB and _HAS_PYOTP, "passlib/pyotp absents sur l'hôte")
    def test_non_regression_V6_head_200_no_store_on_302_and_user_manager_assets_bypass(self) -> None:
        client = _build_assets_test_client()
        with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": str(self.mirror_dir)}):
            r_head = client.head("/echo/v1/assets/mermaid/11.17.2/mermaid.min.js")
        self.assertEqual(r_head.status_code, 200)
        self.assertEqual(r_head.headers.get("access-control-allow-origin"), "*")

        with tempfile.TemporaryDirectory() as empty_tmp:
            with tempfile.TemporaryDirectory() as auth_tmp:
                env_check = dict(os.environ)
                env_check.update(
                    {
                        "ECHO_VENDOR_ASSETS_DIR": empty_tmp,
                        "ECHO_ASSETS_MODE": "local_first",
                        "AUTH_DB_PATH": str(Path(auth_tmp) / "auth.db"),
                        "TEST_AUTH_DB": str(Path(auth_tmp) / "auth.db"),
                    }
                )
                p_auth = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import os; from unittest import mock; from fastapi.testclient import TestClient; import auth_server; "
                        "auth_server.DB_PATH = os.environ['TEST_AUTH_DB']; auth_server.init_db(); "
                        "c = TestClient(auth_server.app); "
                        "r302 = c.get('/vendor-assets/fontsource-inter/5.0.16/inter-latin-400-normal.woff2', follow_redirects=False); "
                        "print(r302.status_code, r302.headers.get('cache-control'))",
                    ],
                    cwd=str(REPO_ROOT / "24-docker-echo-auth-manager"),
                    env=env_check,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_auth.returncode, 0, msg=p_auth.stderr)
                self.assertEqual(p_auth.stdout.strip().splitlines()[-1], "302 no-store")

                env_check["ECHO_VENDOR_ASSETS_DIR"] = str(self.mirror_dir)
                p_auth_head = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import os; from fastapi.testclient import TestClient; import auth_server; "
                        "auth_server.DB_PATH = os.environ['TEST_AUTH_DB']; auth_server.init_db(); "
                        "c = TestClient(auth_server.app); "
                        "rh = c.head('/vendor-assets/fontsource-inter/5.0.16/inter-latin-400-normal.woff2'); "
                        "print(rh.status_code)",
                    ],
                    cwd=str(REPO_ROOT / "24-docker-echo-auth-manager"),
                    env=env_check,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_auth_head.returncode, 0, msg=p_auth_head.stderr)
                self.assertEqual(p_auth_head.stdout.strip().splitlines()[-1], "200")

                env_check["ECHO_VENDOR_ASSETS_DIR"] = empty_tmp
                p_admin_302 = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import core.config as cfg, routes.routes; "
                        "r = cfg.app.test_client().get('/vendor-assets/bootstrap/5.3.0/bootstrap.min.css', follow_redirects=False); "
                        "print(r.status_code, r.headers.get('Cache-Control'))",
                    ],
                    cwd=str(REPO_ROOT / "20-docker-admin-manager"),
                    env=env_check,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_admin_302.returncode, 0, msg=p_admin_302.stderr)
                self.assertEqual(p_admin_302.stdout.strip().splitlines()[-1], "302 no-store")

                p_user_302 = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import core.config as cfg, core.security, routes.routes; "
                        "r = cfg.app.test_client().get('/vendor-assets/bootstrap/5.3.0/bootstrap.min.css', follow_redirects=False); "
                        "print(r.status_code, r.headers.get('Cache-Control'))",
                    ],
                    cwd=str(REPO_ROOT / "27-docker-user-manager"),
                    env=env_check,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(p_user_302.returncode, 0, msg=p_user_302.stderr)
                self.assertEqual(p_user_302.stdout.strip().splitlines()[-1], "302 no-store")


if __name__ == "__main__":
    unittest.main()
