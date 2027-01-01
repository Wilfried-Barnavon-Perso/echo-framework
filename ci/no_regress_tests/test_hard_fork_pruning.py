# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression de la bascule souveraine ECHO V7 (100 % Apache 2.0, zéro Open WebUI)."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WEBUI = REPO_ROOT / "16-docker-echo-webui"
BACKEND = WEBUI / "backend"
SRC = WEBUI / "src"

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
    "prosemirror-keymap",
    "prosemirror-schema-list",
    "prosemirror-tables",
    "socket.io-client",
    "sql.js",
    "three",
    "undici",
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
    "chart.js",
    "codemirror",
    "@codemirror/language-data",
    "@tiptap/core",
    "@tiptap/pm",
    "jszip",
    "dompurify",
    "sortablejs",
)

REMOVED_PY_PACKAGES = (
    "python-socketio",
    "redis",
    "aiosqlite",
    "starsessions",
    "sqlalchemy",
    "alembic",
    "langchain-core",
    "mcp",
    "pydub",
    "soundfile",
    "requests",
    "validators",
    "pandas",
)

KEPT_PY_PACKAGES = (
    "fastapi",
    "uvicorn",
    "pydantic",
    "orjson",
    "cryptography",
    "pyotp",
    "bcrypt",
    "argon2-cffi",
    "PyJWT",
    "aiohttp",
    "aiofiles",
    "httpx",
    "asyncssh",
    "dulwich",
    "edge-tts",
    "markitdown",
    "imageio-ffmpeg",
    "filetype",
)


class TestV7AtomicCutoverInvariants(unittest.TestCase):
    def test_open_webui_legacy_artifacts_removed(self) -> None:
        for rel in (
            "backend/open_webui",
            "backend/start.sh",
            "backend/dev.sh",
            "backend/start_windows.bat",
            "v7_ui",
            "crypto",
            "scripts/encryption",
            "scripts/i18n",
            "static/sql.js",
            "static/BRANDING.md",
            "static/static/BRANDING.md",
            "LICENSE",
            "LICENSE_HISTORY",
            "UPSTREAM_LOCK.json",
            "pyproject.toml",
        ):
            self.assertFalse((WEBUI / rel).exists(), f"Résidu OWUI présent : {rel}")

    def test_dockerfile_python314_and_echo_server(self) -> None:
        df = (WEBUI / "Dockerfile").read_text(encoding="utf-8")
        ui_ver = (WEBUI / "UI_VERSION").read_text(encoding="utf-8").strip()
        self.assertIn("FROM python:3.14-slim-trixie AS base", df)
        self.assertIn("--max-old-space-size=4096", df)
        self.assertIn("uvicorn", df)
        self.assertIn("echo_server.app:app", df)
        self.assertIn(f'LABEL version="{ui_ver}"', df)
        self.assertNotIn("crypto:verify", df)
        self.assertNotIn("LICENSE_HISTORY", df)
        self.assertNotIn("open_webui/static", df)

    def test_requirements_purged_and_active_deps_preserved(self) -> None:
        req_text = (BACKEND / "requirements.txt").read_text(encoding="utf-8")
        pkg_names = {
            re.split(r"[\s\[=<>!]", line.strip(), maxsplit=1)[0].lower()
            for line in req_text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        for removed in REMOVED_PY_PACKAGES:
            self.assertNotIn(removed.lower(), pkg_names, f"Paquet interdit encore présent : {removed}")
        for kept in KEPT_PY_PACKAGES:
            self.assertIn(kept.lower(), pkg_names, f"Paquet actif manquant : {kept}")

    def test_npm_packages_purged_and_echo_packages_kept(self) -> None:
        pkg = json.loads((WEBUI / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg.get("name"), "echo-webui")
        self.assertEqual(pkg.get("version"), "7.0.0")
        deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
        for removed in REMOVED_NPM_PACKAGES:
            self.assertNotIn(removed, deps, f"Dépendance npm supprimée encore présente : {removed}")
        for kept in KEPT_ECHO_NPM_PACKAGES:
            self.assertIn(kept, deps, f"Dépendance npm ECHO manquante : {kept}")

    def test_six_official_locales_and_no_translation_json(self) -> None:
        legacy_locales = list((SRC / "lib" / "i18n" / "locales").glob("*/translation.json"))
        self.assertEqual(legacy_locales, [])
        lang_json = json.loads((SRC / "lib" / "i18n" / "locales" / "languages.json").read_text(encoding="utf-8"))
        codes = {entry["code"] for entry in lang_json}
        self.assertEqual(codes, {"fr-FR", "en-US", "es-ES", "de-DE", "it-IT", "pt-PT"})

    def test_apache2_legal_files_single_license(self) -> None:
        notice = (REPO_ROOT / "NOTICE").read_text(encoding="utf-8")
        credits = (REPO_ROOT / "CREDITS.md").read_text(encoding="utf-8")
        risk = (REPO_ROOT / "RISK.md").read_text(encoding="utf-8")
        self.assertIn("Apache License, Version 2.0", notice)
        self.assertNotIn("DUAL LICENSING SCOPE", notice)
        self.assertNotIn("Clause 4", notice)
        self.assertNotIn("Open WebUI License", credits)
        self.assertNotIn("Open WebUI License", risk)
        self.assertIn("v7.0.0", risk)


if __name__ == "__main__":
    unittest.main()
