# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires echo_i18n et parité des 6 catalogues locales."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_i18n  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
_PY_CALL_RE = re.compile(r"\bt\(\s*[\"'](echo\.[a-zA-Z0-9_.-]+)[\"']")
_UI_CALL_RE = re.compile(
    r"\$i18n\.t\(\s*[\"'](echo\.[a-zA-Z0-9_.-]+)[\"']"
)
_PROD_DIRS = (
    "10-owui-pipes",
    "11-owui-filters",
    "12-owui-tools",
    "13-owui-actions",
    "14-owui-libs",
    "15-owui-events",
    "16-docker-echo-webui",
    "20-docker-admin-manager",
    "24-docker-echo-auth-manager",
    "27-docker-user-manager",
)
_IGNORED_DIRS = frozenset(
    {
        "node_modules",
        ".venv",
        ".tmp_audit",
        "ci",
        "build",
        "dist",
        "__pycache__",
        "static",
    }
)
_SCAN_EXTS = (".py", ".svelte", ".ts", ".html")


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    echo_i18n.reload_catalogs()
    _ISOLATION_GUARD.restore()


class TestEchoI18nUnit(unittest.TestCase):
    """Tests unitaires complets du moteur echo_i18n."""

    def tearDown(self) -> None:
        echo_i18n.reload_catalogs()

    def test_normalize_lang(self) -> None:
        self.assertEqual(echo_i18n.normalize_lang("fr-CA"), "fr")
        self.assertEqual(echo_i18n.normalize_lang("pt-BR"), "pt")
        self.assertEqual(echo_i18n.normalize_lang("es_MX"), "es")
        self.assertEqual(
            echo_i18n.normalize_lang("fr-CA,fr;q=0.9,en;q=0.8"), "fr"
        )
        self.assertEqual(
            echo_i18n.normalize_lang("de;q=0.5, it;q=0.9, en;q=0.8"), "it"
        )
        self.assertEqual(
            echo_i18n.normalize_lang("fr;q=0, de;q=0.0, es;q=0.4"), "es"
        )
        self.assertEqual(
            echo_i18n.normalize_lang("fr;q=0, en;q=0"), "en"
        )
        self.assertEqual(echo_i18n.normalize_lang(None), "en")
        self.assertEqual(echo_i18n.normalize_lang(""), "en")
        self.assertEqual(echo_i18n.normalize_lang("ja-JP"), "en")
        self.assertEqual(
            echo_i18n.normalize_lang("ja-JP", default=""), ""
        )

    def test_normalize_bcp47(self) -> None:
        self.assertEqual(echo_i18n.normalize_bcp47("fr"), "fr-FR")
        self.assertEqual(echo_i18n.normalize_bcp47("es_mx"), "es-MX")
        self.assertEqual(echo_i18n.normalize_bcp47("pt-br"), "pt-BR")
        self.assertEqual(
            echo_i18n.normalize_bcp47("de;q=0.4, fr-CA;q=0.9"), "fr-CA"
        )
        self.assertEqual(echo_i18n.normalize_bcp47("zz"), "en-US")
        self.assertEqual(
            echo_i18n.normalize_bcp47(None, default="fr-FR"), "fr-FR"
        )

    def test_build_accept_language(self) -> None:
        self.assertEqual(
            echo_i18n.build_accept_language("es-ES"),
            "es-ES,es;q=0.9,en-US;q=0.8,en;q=0.7",
        )
        self.assertEqual(
            echo_i18n.build_accept_language("en-US"),
            "en-US,en;q=0.9",
        )

    def test_translate_and_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(
                os.path.join(tmpdir, "fr.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump(
                    {
                        "echo.common.ok": "OK",
                        "echo.common.delete_item_confirm": (
                            "Supprimer « {{name}} » ? {a: 1}"
                        ),
                    },
                    fh,
                )
            with open(
                os.path.join(tmpdir, "en.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump(
                    {
                        "echo.common.ok": "OK",
                        "echo.common.only_en": "English only",
                        "echo.common.delete_item_confirm": (
                            "Delete {{name}}? {a: 1}"
                        ),
                    },
                    fh,
                )
            with mock.patch.object(echo_i18n, "LOCALES_DIR", tmpdir):
                echo_i18n.reload_catalogs()
                self.assertEqual(echo_i18n.t("echo.common.ok", "fr"), "OK")
                self.assertEqual(
                    echo_i18n.t("echo.common.only_en", "fr"), "English only"
                )
                self.assertEqual(
                    echo_i18n.t("echo.common.only_en", "ja-JP"),
                    "English only",
                )
                self.assertEqual(
                    echo_i18n.t("echo.unknown.key", "fr"), "echo.unknown.key"
                )
                self.assertEqual(
                    echo_i18n.t(
                        "echo.common.delete_item_confirm",
                        "fr",
                        name="test.txt",
                    ),
                    "Supprimer « test.txt » ? {a: 1}",
                )
                self.assertEqual(
                    echo_i18n.t(
                        "echo.common.delete_item_confirm",
                        "en",
                        other="ignored",
                    ),
                    "Delete {{name}}? {a: 1}",
                )
                self.assertEqual(echo_i18n.load_catalog("ja"), {})

    def test_get_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(
                os.path.join(tmpdir, "en.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump(
                    {
                        "echo.common.ok": "OK",
                        "echo.common.only_en": "Fallback EN",
                        "echo.other.key": "Other",
                    },
                    fh,
                )
            with open(
                os.path.join(tmpdir, "fr.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump(
                    {
                        "echo.common.ok": "D'accord",
                        "echo.other.key": "Autre",
                    },
                    fh,
                )
            with mock.patch.object(echo_i18n, "LOCALES_DIR", tmpdir):
                echo_i18n.reload_catalogs()
                cat = echo_i18n.get_catalog(
                    "fr", prefixes=("echo.common.",)
                )
                self.assertEqual(
                    cat,
                    {
                        "echo.common.ok": "D'accord",
                        "echo.common.only_en": "Fallback EN",
                    },
                )

    def test_resolve_request_lang(self) -> None:
        with mock.patch.dict(
            os.environ, {"ECHO_DEFAULT_LOCALE": "es-ES"}, clear=False
        ):
            self.assertEqual(
                echo_i18n.resolve_request_lang(
                    {"Accept-Language": "de-DE"},
                    cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "pt-BR"},
                ),
                "pt",
            )
            self.assertEqual(
                echo_i18n.resolve_request_lang(
                    {"accept-language": "it-IT,fr;q=0.8"},
                    cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "zz"},
                ),
                "it",
            )
            self.assertEqual(
                echo_i18n.resolve_request_lang(
                    {"Accept-Language": "ja-JP"}, cookies={}
                ),
                "es",
            )

    def test_resolve_user_locale_tz(self) -> None:
        class _FakeStateMgr:
            def __init__(self, uid: str) -> None:
                self.uid = uid

            def get_setting(self, key: str) -> str:
                if key == "user_locale":
                    return "de_DE"
                if key == "user_timezone":
                    return "Europe/Berlin"
                return ""

        fake_mod = types.ModuleType("echo_state_manager")
        fake_mod.EchoStateManager = _FakeStateMgr  # type: ignore[attr-defined]

        with mock.patch.dict(
            sys.modules, {"echo_state_manager": fake_mod}
        ), mock.patch.dict(
            os.environ,
            {"ECHO_DEFAULT_LOCALE": "it-IT", "TZ": "Europe/Rome"},
            clear=False,
        ):
            self.assertEqual(
                echo_i18n.resolve_user_locale_tz(
                    "u1",
                    {
                        "{{USER_LANGUAGE}}": "fr-CA",
                        "{{CURRENT_TIMEZONE}}": "America/Toronto",
                    },
                ),
                ("fr-CA", "America/Toronto"),
            )
            self.assertEqual(
                echo_i18n.resolve_user_locale_tz(
                    "u1",
                    {
                        "{{USER_LANGUAGE}}": "Unknown",
                        "{{CURRENT_TIMEZONE}}": "Inconnu",
                    },
                ),
                ("de-DE", "Europe/Berlin"),
            )
            self.assertEqual(
                echo_i18n.resolve_user_locale_tz(
                    None,
                    {
                        "{{USER_LANGUAGE}}": "none",
                        "{{CURRENT_TIMEZONE}}": "",
                    },
                ),
                ("it-IT", "Europe/Rome"),
            )

    def test_load_catalog_auto_reloads_on_file_change_without_explicit_clear(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fr_path = Path(tmpdir) / "fr.json"
            en_path = Path(tmpdir) / "en.json"
            fr_path.write_text(
                json.dumps({"echo.test.hot": "Avant"}), encoding="utf-8"
            )
            en_path.write_text(
                json.dumps({"echo.test.hot": "Before"}), encoding="utf-8"
            )
            with mock.patch.object(echo_i18n, "LOCALES_DIR", tmpdir):
                echo_i18n.reload_catalogs()
                try:
                    self.assertEqual(
                        echo_i18n.t("echo.test.hot", lang="fr"), "Avant"
                    )
                    st = os.stat(fr_path)
                    fr_path.write_text(
                        json.dumps(
                            {
                                "echo.test.hot": "Apres modification",
                                "echo.test.new": "Nouvelle cle",
                            }
                        ),
                        encoding="utf-8",
                    )
                    os.utime(fr_path, (st.st_atime + 2, st.st_mtime + 2))
                    # Sans appeler reload_catalogs()
                    self.assertEqual(
                        echo_i18n.t("echo.test.hot", lang="fr"),
                        "Apres modification",
                    )
                    self.assertEqual(
                        echo_i18n.t("echo.test.new", lang="fr"),
                        "Nouvelle cle",
                    )
                    fr_path.unlink()
                    self.assertEqual(echo_i18n.load_catalog("fr"), {})
                finally:
                    echo_i18n.reload_catalogs()


class TestI18nCatalogParity(unittest.TestCase):
    """Vérifie encodage, parité des 6 langues, placeholders et appels code."""

    def test_catalog_files_encoding_and_parity(self) -> None:
        locales_dir = LIBS_DIR / "locales"
        catalogs: dict[str, dict[str, str]] = {}

        for lang in echo_i18n.SUPPORTED_LANGS:
            path = locales_dir / f"{lang}.json"
            self.assertTrue(path.is_file(), f"Catalogue manquant : {path}")
            raw = path.read_bytes()
            self.assertFalse(
                raw.startswith(b"\xef\xbb\xbf"), f"BOM détecté dans {path}"
            )
            self.assertNotIn(b"\r\n", raw, f"CRLF détecté dans {path}")
            data = json.loads(raw.decode("utf-8"))
            self.assertIsInstance(data, dict)
            self.assertTrue(data, f"Catalogue vide : {path}")
            for key, val in data.items():
                self.assertIsInstance(key, str)
                self.assertTrue(
                    key.startswith("echo."),
                    f"Clé invalide dans {path}: {key}",
                )
                self.assertIsInstance(
                    val, str, f"Valeur non-str dans {path}: {key}"
                )
                self.assertTrue(
                    val.strip(), f"Valeur vide dans {path}: {key}"
                )
            catalogs[lang] = data

        master = catalogs[echo_i18n.MASTER_LANG]
        master_keys = set(master.keys())
        for lang in echo_i18n.SUPPORTED_LANGS:
            if lang == echo_i18n.MASTER_LANG:
                continue
            lang_keys = set(catalogs[lang].keys())
            missing = sorted(master_keys - lang_keys)
            extra = sorted(lang_keys - master_keys)
            self.assertEqual(
                missing,
                [],
                f"Clés manquantes dans {lang}.json: {missing}",
            )
            self.assertEqual(
                extra, [], f"Clés en trop dans {lang}.json: {extra}"
            )
            for key in master_keys:
                expected_ph = sorted(_PLACEHOLDER_RE.findall(master[key]))
                actual_ph = sorted(
                    _PLACEHOLDER_RE.findall(catalogs[lang][key])
                )
                self.assertEqual(
                    actual_ph,
                    expected_ph,
                    f"Placeholders divergents pour {key} dans {lang}.json",
                )

    def test_code_keys_exist_in_master_catalog(self) -> None:
        fr_path = LIBS_DIR / "locales" / f"{echo_i18n.MASTER_LANG}.json"
        fr_catalog = json.loads(fr_path.read_text(encoding="utf-8"))
        missing_calls: list[str] = []

        for subdir in _PROD_DIRS:
            root_dir = REPO_ROOT / subdir
            if not root_dir.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root_dir):
                dirnames[:] = [
                    d for d in dirnames if d not in _IGNORED_DIRS
                ]
                for fname in filenames:
                    if not fname.endswith(_SCAN_EXTS):
                        continue
                    fpath = Path(dirpath) / fname
                    content = fpath.read_text(
                        encoding="utf-8", errors="replace"
                    )
                    rel = fpath.relative_to(REPO_ROOT).as_posix()
                    for pattern in (_PY_CALL_RE, _UI_CALL_RE):
                        for match in pattern.finditer(content):
                            key = match.group(1)
                            if key not in fr_catalog:
                                missing_calls.append(f"{rel}: {key}")

        self.assertEqual(
            missing_calls,
            [],
            f"Clés i18n absentes de fr.json : {missing_calls}",
        )


if __name__ == "__main__":
    unittest.main()
