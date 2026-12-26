# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression pour le dégraissage Hard-Fork ECHO v6 (Lots 1 Backend & 2 Frontend)."""

from __future__ import annotations

import ast
import csv
import json
import logging
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WEBUI = REPO_ROOT / "16-docker-echo-webui"
BACKEND = WEBUI / "backend" / "open_webui"
SRC = WEBUI / "src"
FILES_ROUTER = BACKEND / "routers" / "files.py"

REMOVED_NPM_PACKAGES = (
    "@types/three",
    "@azure/msal-browser",
    "@codemirror/lang-javascript",
    "@codemirror/lang-python",
    "@novnc/novnc",
    "@pixiv/three-vrm",
    "@pixiv/three-vrm-animation",
    "@tiptap/extension-link",
    "leaflet",
    "prosemirror-commands",
    "prosemirror-schema-list",
    "prosemirror-tables",
    "sql.js",
    "three",
    "xlsx",
    "y-prosemirror",
    "y-protocols",
    "yjs",
)

KEPT_ECHO_NPM_PACKAGES = (
    "@xyflow/svelte",
    "jspdf",
    "html2canvas-pro",
    "pdfjs-dist",
    "docx-preview",
    "vega",
    "vega-lite",
    "alpinejs",
    "codemirror",
    "@codemirror/language-data",
    "@tiptap/core",
    "@tiptap/pm",
    "jszip",
    "dompurify",
)

OFFICIAL_ECHO_LOCALES = {"de-DE", "en-US", "es-ES", "fr-FR", "it-IT", "pt-PT"}

FORBIDDEN_CLIENT_IMPORTS = (
    "xlsx",
    "@novnc/novnc",
    "three",
    "@pixiv/three-vrm",
    "@pixiv/three-vrm-animation",
    "@azure/msal-browser",
    "yjs",
    "y-prosemirror",
    "y-protocols",
    "sql.js",
    "leaflet",
)

TARGET_ASSIGN_NAMES = {
    "_OFFICE_PREVIEW_EXTENSIONS",
    "_OFFICE_PREVIEW_MAX_BYTES",
    "_OFFICE_PREVIEW_MAX_CHARS",
    "_OFFICE_PREVIEW_MAX_REPEATED_COLS",
}

TARGET_FUNC_NAMES = {
    "_escape_md_cell",
    "_rows_to_gfm_table",
    "_ods_to_markdown",
    "_csv_to_markdown",
    "_convert_spreadsheet_to_markdown_sync",
}


def _parse_requirement_names(req_path: Path) -> set[str]:
    names: set[str] = set()
    for raw_line in req_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        name = re.split(r"[\[\]=><!~; ]", line, maxsplit=1)[0].strip().lower()
        if name:
            names.add(name)
    return names


def _load_spreadsheet_preview_namespace() -> dict:
    """Charge les constantes et helpers de prévisualisation tableur via AST."""
    source = FILES_ROUTER.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(FILES_ROUTER))
    selected_nodes: list[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & TARGET_ASSIGN_NAMES:
                selected_nodes.append(node)
        elif isinstance(node, ast.FunctionDef):
            if node.name in TARGET_FUNC_NAMES:
                selected_nodes.append(node)

    module = ast.Module(body=selected_nodes, type_ignores=[])
    ns: dict = {
        "Path": Path,
        "ET": ET,
        "csv": csv,
        "zipfile": zipfile,
        "log": logging.getLogger("test_office_preview"),
    }
    exec(compile(module, str(FILES_ROUTER), "exec"), ns)
    return ns


class TestHardForkLot1Pruning(unittest.TestCase):
    def test_upstream_lock_frozen(self) -> None:
        lock = json.loads((WEBUI / "UPSTREAM_LOCK.json").read_text(encoding="utf-8"))
        self.assertEqual(lock.get("fork_status"), "frozen_hard_fork")

    def test_dead_owui_routers_removed(self) -> None:
        dead_routers = (
            "ollama.py",
            "retrieval.py",
            "channels.py",
            "notes.py",
            "knowledge.py",
            "memories.py",
            "evaluations.py",
            "skills.py",
            "terminals.py",
        )
        routers_dir = BACKEND / "routers"
        for filename in dead_routers:
            self.assertFalse(
                (routers_dir / filename).exists(),
                f"Routeur mort toujours présent: routers/{filename}",
            )

    def test_retrieval_pruned_and_web_utils_ssrf_intact(self) -> None:
        retrieval_dir = BACKEND / "retrieval"
        for rel in ("loaders", "models", "vector", "utils.py", "external.py"):
            self.assertFalse(
                (retrieval_dir / rel).exists(),
                f"Chemin retrieval mort toujours présent: retrieval/{rel}",
            )

        web_utils = retrieval_dir / "web" / "utils.py"
        self.assertTrue(web_utils.is_file(), "retrieval/web/utils.py doit être conservé")
        source = web_utils.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(web_utils))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name.startswith("langchain"),
                        f"Import langchain interdit dans retrieval/web/utils.py: {alias.name}",
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertFalse(
                    node.module.startswith("langchain"),
                    f"Import langchain interdit dans retrieval/web/utils.py: {node.module}",
                )

        top_defs = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        expected_symbols = (
            "validate_url",
            "assert_identity_encoding",
            "is_identity_encoding",
            "get_ssrf_safe_session",
            "get_ssrf_safe_requests_session",
        )
        for symbol in expected_symbols:
            self.assertIn(symbol, top_defs, f"Symbole SSRF manquant dans retrieval/web/utils.py: {symbol}")

    def test_pyodide_and_code_execution_removed(self) -> None:
        removed_files = (
            "scripts/prepare-pyodide.js",
            "src/lib/pyodide/createPyodideWorker.ts",
            "src/lib/pyodide/pyodideSandboxHost.ts",
            "src/lib/workers/pyodide.worker.ts",
            "src/lib/components/chat/PyodideFileNav.svelte",
            "src/lib/components/admin/Settings/CodeExecution.svelte",
        )
        for rel in removed_files:
            self.assertFalse((WEBUI / rel).exists(), f"Fichier Pyodide toujours présent: {rel}")

        pkg = json.loads((WEBUI / "package.json").read_text(encoding="utf-8"))
        self.assertNotIn("pyodide", pkg.get("dependencies", {}))
        self.assertNotIn("pyodide:fetch", pkg.get("scripts", {}))
        for script_name, script_cmd in pkg.get("scripts", {}).items():
            self.assertNotIn("pyodide", script_cmd.lower(), f"Référence pyodide dans scripts.{script_name}")

        dockerfile = (WEBUI / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("pyodide", dockerfile.lower())

    def test_requirements_pruned_and_active_deps_preserved(self) -> None:
        req_path = WEBUI / "backend" / "requirements.txt"
        req_text = req_path.read_text(encoding="utf-8")
        pkg_names = _parse_requirement_names(req_path)

        purged_packages = (
            "boto3",
            "azure-identity",
            "azure-storage-blob",
            "azure-ai-documentintelligence",
            "azure-search-documents",
            "google-cloud-storage",
            "googleapis-common-protos",
            "ldap3",
            "pycrdt",
            "black",
            "tiktoken",
            "qdrant-client",
            "openai",
            "anthropic",
            "langchain-classic",
            "langchain-text-splitters",
            "pyarrow",
            "ddgs",
            "youtube-transcript-api",
            "psycopg",
            "psycopg2-binary",
            "pgvector",
            "pymysql",
            "av",
            "mgzip",
        )
        for pkg in purged_packages:
            self.assertNotIn(pkg, pkg_names, f"Paquet purgé encore présent dans requirements.txt: {pkg}")

        self.assertIn("markitdown[docx,pptx,xlsx,xls,pdf]>=0.1.1,<1.0.0", req_text)
        for kept in ("itsdangerous", "langchain-core", "imageio-ffmpeg"):
            self.assertIn(kept, pkg_names, f"Dépendance active manquante dans requirements.txt: {kept}")


class TestHardForkLot2FrontendPruning(unittest.TestCase):
    def test_dead_npm_packages_removed_and_echo_packages_kept(self) -> None:
        pkg = json.loads((WEBUI / "package.json").read_text(encoding="utf-8"))
        lock_raw = (WEBUI / "package-lock.json").read_text(encoding="utf-8")
        lock = json.loads(lock_raw)

        pkg_deps = {
            **pkg.get("dependencies", {}),
            **pkg.get("devDependencies", {}),
        }
        lock_root = lock.get("packages", {}).get("", {})
        lock_deps = {
            **lock_root.get("dependencies", {}),
            **lock_root.get("devDependencies", {}),
        }

        for name in REMOVED_NPM_PACKAGES:
            self.assertNotIn(name, pkg_deps, f"package.json garde {name}")
            self.assertNotIn(
                name, lock_deps, f"package-lock.json garde {name}"
            )

        for name in KEPT_ECHO_NPM_PACKAGES:
            self.assertIn(name, pkg_deps, f"package.json a perdu {name}")
            self.assertIn(name, lock_deps, f"package-lock.json a perdu {name}")

        vite_cfg = (WEBUI / "vite.config.ts").read_text(encoding="utf-8")
        self.assertNotIn("novnc", vite_cfg.lower())

    def test_locales_pruned_to_six_official_echo_languages(self) -> None:
        locales_dir = SRC / "lib" / "i18n" / "locales"
        dirs = {p.name for p in locales_dir.iterdir() if p.is_dir()}
        self.assertEqual(dirs, OFFICIAL_ECHO_LOCALES)

        languages_raw = (locales_dir / "languages.json").read_text(
            encoding="utf-8"
        )
        languages = json.loads(languages_raw)
        codes = {entry["code"] for entry in languages}
        self.assertEqual(len(languages), 6)
        self.assertEqual(codes, OFFICIAL_ECHO_LOCALES)

        i18n_index = (SRC / "lib" / "i18n" / "index.ts").read_text(
            encoding="utf-8"
        )
        self.assertIn("?? 'en-US'", i18n_index)

    def test_dead_ui_trees_removed_and_echo_routes_preserved(self) -> None:
        removed_paths = (
            "src/routes/(app)/notes",
            "src/lib/components/notes",
            "src/lib/apis/notes",
            "src/routes/(app)/playground",
            "src/lib/components/playground",
            "src/lib/components/workspace/Knowledge",
            "src/lib/components/workspace/Tools",
            "src/lib/components/workspace/Skills",
            "src/lib/components/workspace/Models/ModelEditor.svelte",
            "src/lib/components/admin/Settings/Models.svelte",
            "src/lib/components/admin/Evaluations",
            "src/lib/components/common/ExcelPreview.svelte",
            "src/lib/utils/excelToTable.ts",
            "src/lib/components/common/ModelPreview.svelte",
            "src/lib/components/chat/FileNav/SqliteView.svelte",
            "src/lib/components/common/Valves/MapSelector.svelte",
            "src/lib/components/common/RichTextInput/Collaboration.ts",
            "src/lib/utils/onedrive-file-picker.ts",
            "src/lib/components/chat/ChatTabs/ChromeBrowser.svelte",
            "src/lib/types/novnc.d.ts",
            "src/lib/utils/voice-avatar.ts",
        )
        for rel in removed_paths:
            self.assertFalse(
                (WEBUI / rel).exists(), f"Chemin mort toujours présent : {rel}"
            )

        kept_paths = (
            "src/routes/(app)/workspace/skills/+page.svelte",
            "src/lib/components/echo/EchoSkills.svelte",
            "src/lib/components/admin/Settings/EchoAdminModels.svelte",
            "src/lib/components/admin/Analytics/ModelActivityChart.svelte",
            "src/lib/components/admin/Settings/Models/Manage/"
            "ManageOllama.svelte",
        )
        for rel in kept_paths:
            self.assertTrue(
                (WEBUI / rel).exists(), f"Fichier ECHO requis manquant : {rel}"
            )

    def test_zero_dead_client_imports_and_markitdown_preview_helper(
        self,
    ) -> None:
        escaped = "|".join(re.escape(pkg) for pkg in FORBIDDEN_CLIENT_IMPORTS)
        import_pattern = (
            rf"""(?:import|export)\s+[^;]*?from\s+['"](?:{escaped})['"]"""
            rf"""|import\(\s*['"](?:{escaped})['"]\s*\)"""
        )
        import_re = re.compile(import_pattern, re.DOTALL)
        offenders: list[str] = []
        for path in SRC.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in {".ts", ".js", ".svelte"}:
                continue
            if "lib/i18n/locales/" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if import_re.search(text):
                offenders.append(path.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(offenders, [], f"Imports morts : {offenders}")

        modal_path = (
            SRC / "lib" / "components" / "common" / "FileItemModal.svelte"
        )
        modal_src = modal_path.read_text(encoding="utf-8")
        self.assertIn("getFileOfficePreviewById", modal_src)
        router_src = FILES_ROUTER.read_text(encoding="utf-8")
        self.assertIn("@router.get('/{id}/office-preview')", router_src)

        ns = _load_spreadsheet_preview_namespace()
        convert = ns["_convert_spreadsheet_to_markdown_sync"]
        self.assertIn("_OFFICE_PREVIEW_EXTENSIONS", ns)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            csv_path = tmp_dir / "sample.csv"
            csv_path.write_text(
                "Nom,Valeur\nAlpha,10|20\nBeta,30\n", encoding="utf-8"
            )
            md_csv, truncated_csv = convert(csv_path, ".csv")
            self.assertFalse(truncated_csv)
            self.assertIn("Nom", md_csv)
            self.assertIn("Alpha", md_csv)
            self.assertIn("Beta", md_csv)
            self.assertIn("|", md_csv)

            ods_path = tmp_dir / "sample.ods"
            content_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<office:document-content "
                'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:'
                '1.0" '
                'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:'
                '1.0" '
                'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                "<office:body><office:spreadsheet>"
                '<table:table table:name="Feuille1">'
                "<table:table-row>"
                "<table:table-cell><text:p>ColA</text:p></table:table-cell>"
                "<table:table-cell><text:p>ColB</text:p></table:table-cell>"
                "</table:table-row>"
                "<table:table-row>"
                "<table:table-cell><text:p>Val1</text:p></table:table-cell>"
                "<table:table-cell><text:p>Val2</text:p></table:table-cell>"
                "</table:table-row>"
                "</table:table>"
                "</office:spreadsheet></office:body></office:document-content>"
            )
            with zipfile.ZipFile(ods_path, "w") as zf:
                zf.writestr("content.xml", content_xml)
            md_ods, truncated_ods = convert(ods_path, ".ods")
            self.assertFalse(truncated_ods)
            self.assertIn("| ColA | ColB |", md_ods)
            self.assertIn("| Val1 | Val2 |", md_ods)

    def test_credits_and_notice_pruned_preserving_owui_clause4(self) -> None:
        credits = (REPO_ROOT / "CREDITS.md").read_text(encoding="utf-8")
        notice = (REPO_ROOT / "NOTICE").read_text(encoding="utf-8")

        for removed_name in ("noVNC", "Three.js", "Yjs"):
            self.assertNotIn(
                removed_name, credits, f"CREDITS.md garde {removed_name}"
            )
            self.assertNotIn(
                removed_name, notice, f"NOTICE garde {removed_name}"
            )

        for kept_name in ("Tiptap", "CodeMirror 6"):
            self.assertIn(
                kept_name, credits, f"CREDITS.md a perdu {kept_name}"
            )
            self.assertIn(kept_name, notice, f"NOTICE a perdu {kept_name}")

        self.assertTrue((WEBUI / "LICENSE").is_file())
        self.assertTrue((WEBUI / "LICENSE_HISTORY").is_file())
        self.assertIn(
            "OPEN WEBUI LICENSE — CLAUSE 4 COMPLIANCE NOTICE", notice
        )
        self.assertIn("50 user", notice)


if __name__ == "__main__":
    unittest.main()
