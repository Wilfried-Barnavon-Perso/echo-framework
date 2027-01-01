# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Suites de tests i18n runtime, routeur /echo/v1/i18n, hooks SvelteKit et Valves OWUI."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from fastapi import HTTPException
import importlib.util
import json
import os
import re
import types
from unittest import mock
import ast
import logging
import pathlib
from pydantic import BaseModel, ConfigDict

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
FRONTEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "src"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_i18n  # noqa: E402
import echo_terminals  # noqa: E402
from _test_stubs import load_terminals_router_module as _shared_load_terminals_router_module  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    echo_i18n.reload_catalogs()
    _ISOLATION_GUARD.restore()


def _load_terminals_router_module():
    """Charge echo/routers/terminals.py avec stubs legers via _test_stubs."""
    return _shared_load_terminals_router_module("echo_audit_terminals_router", api_lang="en")


class TestI18nRuntimeAudit(unittest.IsolatedAsyncioTestCase):
    """Audit runtime i18n backend, routeurs OWUI et marqueurs Frontend."""

    def test_resolve_backend_lang_meta_vars_precedence(self) -> None:
        req = SimpleNamespace(
            cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "fr-FR"},
            headers={"Accept-Language": "fr-FR"},
        )
        lang = echo_i18n.resolve_backend_lang(
            request=req,
            meta_vars={"{{USER_LANGUAGE}}": "en-US"},
        )
        self.assertEqual(lang, "en")

    async def test_echo_terminals_localized_errors(self) -> None:
        fr_snippets = (
            "obligatoire",
            "Mode terminal invalide",
            "introuvable",
            "injoignable",
            "Contexte de session",
        )
        results_ssh = {}
        results_open = {}
        for lang in ("fr", "en", "es", "de", "it", "pt"):
            _, ssh_err = echo_terminals.load_and_validate_ssh_vault_account(
                "u1", "", lang=lang
            )
            self.assertTrue(ssh_err)
            results_ssh[lang] = ssh_err or ""

            res = await echo_terminals.worker_open_terminal(
                "u1", "c1", mode="rdp", lang=lang
            )
            self.assertEqual(res.get("status"), "error")
            self.assertEqual(res.get("error_code"), "invalid_arguments")
            results_open[lang] = str(res.get("error") or "")

            if lang != "fr":
                for bad_fr in fr_snippets:
                    self.assertNotIn(bad_fr, results_ssh[lang])
                    self.assertNotIn(bad_fr, results_open[lang])

        self.assertNotEqual(results_ssh["fr"], results_ssh["en"])
        self.assertNotEqual(results_open["fr"], results_open["en"])

    def test_terminals_router_worker_unreachable_502(self) -> None:
        mod = _load_terminals_router_module()
        messages = (
            "Service Coding Worker unreachable: timeout",
            "Dienst Coding Worker nicht erreichbar: timeout",
            "Servicio Coding Worker no disponible: timeout",
        )
        for msg in messages:
            with self.assertRaises(HTTPException) as ctx:
                mod._raise_worker_http_error(
                    {"error_code": "worker_unreachable", "error": msg},
                    "fallback",
                )
            self.assertEqual(ctx.exception.status_code, 502)
            self.assertEqual(ctx.exception.detail, msg)

    def test_owui_routers_wired_to_echo_be_owui_keys(self) -> None:
        routers_dir = BACKEND_DIR / "echo_server" / "routers"
        consts_src = (BACKEND_DIR / "echo_server" / "constants.py").read_text(encoding="utf-8")
        fn_src = (routers_dir / "functions.py").read_text(encoding="utf-8")
        self.assertIn("echo.be.owui.functions_readonly", consts_src)
        self.assertIn("echo.be.owui.function_history_disabled", consts_src)
        self.assertIn("LOCKED_403_ROUTES.functions_readonly_i18n_key", fn_src)
        self.assertIn("LOCKED_403_ROUTES.function_history_i18n_key", fn_src)
        self.assertNotIn("Fonctions ECHO gérées en lecture seule.", fn_src)
        self.assertNotIn(
            "Historique des versions de fonctions désactivé dans ECHO.",
            fn_src,
        )

        auths_src = (routers_dir / "auths.py").read_text(encoding="utf-8")
        auth_svc_src = (BACKEND_DIR / "echo_server" / "auth_service.py").read_text(encoding="utf-8")
        auth_mod_src = (BACKEND_DIR / "echo_server" / "auth.py").read_text(encoding="utf-8")
        combined_auth = consts_src + auths_src + auth_svc_src + auth_mod_src
        self.assertIn("echo.be.owui.auth_managed_by_sso", combined_auth)
        self.assertIn("echo.be.owui.user_cap_reached", combined_auth)
        self.assertNotIn(
            "Gestion des identifiants et clés API déléguée au SSO ECHO.",
            combined_auth,
        )
        self.assertNotIn("utilisateurs atteint", combined_auth)

        chats_src = (routers_dir / "chats.py").read_text(encoding="utf-8")
        chats_svc_src = (BACKEND_DIR / "echo_server" / "chats_service.py").read_text(encoding="utf-8")
        combined_chats = consts_src + chats_src + chats_svc_src
        self.assertIn("echo.be.owui.channel_clone_disabled", combined_chats)
        self.assertNotIn(
            "Le clonage d'un canal multi-utilisateurs est désactivé.",
            combined_chats,
        )

    def test_frontend_i18n_audit_markers(self) -> None:
        i18n_ts = (FRONTEND_DIR / "lib" / "i18n" / "index.ts").read_text(
            encoding="utf-8"
        )
        self.assertIn("syncLocaleCookie", i18n_ts)

        term_menu = (
            FRONTEND_DIR
            / "lib"
            / "components"
            / "echo"
            / "EchoTerminalCreateMenu.svelte"
        ).read_text(encoding="utf-8")
        self.assertNotIn("Nouvelle console locale", term_menu)
        self.assertNotIn("Nouveau terminal local", term_menu)

        codex_tab = (
            FRONTEND_DIR
            / "lib"
            / "components"
            / "echo"
            / "EchoCodexTab.svelte"
        ).read_text(encoding="utf-8")
        self.assertNotIn("[RO]", codex_tab)
        self.assertNotIn("[RW]", codex_tab)

        canvas_tab = (
            FRONTEND_DIR
            / "lib"
            / "components"
            / "echo"
            / "EchoCanvasTab.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("echo.canvas.default_app_title", canvas_tab)

        echo_store = (
            FRONTEND_DIR / "lib" / "stores" / "echo" / "index.ts"
        ).read_text(encoding="utf-8")
        self.assertIn("ECHO_COGNITIVE_MODELS", echo_store)
        self.assertIn("labelKey", echo_store)


_WEBUI_ROOT = REPO_ROOT / "16-docker-echo-webui"


_ROUTER_PATH = (
    _WEBUI_ROOT / "backend" / "echo_server" / "echo" / "routers" / "i18n.py"
)


_MAIN_PATH = _WEBUI_ROOT / "backend" / "echo_server" / "echo_mount.py"


_STACK_YML_PATH = REPO_ROOT / "01-config" / "stack-echo.yml"


_BANNERS_PATH = REPO_ROOT / "01-config" / "webui-banners.json"


_FE_I18N_PATH = _WEBUI_ROOT / "src" / "lib" / "i18n" / "index.ts"


_ECHO_APIS_DIR = _WEBUI_ROOT / "src" / "lib" / "apis" / "echo"


_WEBUI_SRC_DIR = _WEBUI_ROOT / "src"


_LITERAL_KEY_RE = re.compile(r"""['"](echo\.[a-z0-9_]+\.[a-z0-9_.-]+)['"]""")


_LOCALE_FR_RE = re.compile(r"\.toLocale[A-Za-z]*\([^)]*['\"]fr-FR['\"]")


_HARDCODED_FR_ERR_RE = re.compile(
    r"defaultError\s*=\s*['\"][^'\"]*['\"]|"
    r"['\"](?:Échec|Impossible|Erreur\s+API)[^'\"]*['\"]"
)


_IGNORED_DIRS = frozenset(
    {"node_modules", ".venv", ".tmp_audit", "ci", "build", "dist", "__pycache__"}
)


def _load_i18n_router_module() -> types.ModuleType:
    """Charge le routeur i18n en stubbant echo_server.echo.runtime."""
    pkg_es = types.ModuleType("echo_server")
    pkg_es.__path__ = []  # type: ignore[attr-defined]
    pkg_echo = types.ModuleType("echo_server.echo")
    pkg_echo.__path__ = []  # type: ignore[attr-defined]
    mod_runtime = types.ModuleType("echo_server.echo.runtime")

    def _ensure_echo_sys_path() -> None:
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))

    mod_runtime.ensure_echo_sys_path = (  # type: ignore[attr-defined]
        _ensure_echo_sys_path
    )

    stubs = {
        "echo_server": pkg_es,
        "echo_server.echo": pkg_echo,
        "echo_server.echo.runtime": mod_runtime,
    }
    mod_name = "echo_server.echo.routers.i18n"
    spec = importlib.util.spec_from_file_location(mod_name, _ROUTER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Spec introuvable pour {_ROUTER_PATH}")
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(mod)
    return mod


class TestI18nLot2(unittest.TestCase):
    """Suite de validation complète du Lot 2 i18n."""

    def tearDown(self) -> None:
        echo_i18n.reload_catalogs()

    def test_i18n_router_endpoint_behavior(self) -> None:
        router_mod = _load_i18n_router_module()
        handler = router_mod.get_i18n_catalog
        router = router_mod.router

        self.assertEqual(router.dependencies, [])
        for route in router.routes:
            deps = getattr(route, "dependencies", [])
            dep_names = [
                getattr(getattr(d, "dependency", None), "__name__", "")
                for d in deps
            ]
            self.assertNotIn("get_verified_user", dep_names)

        locales_dir = LIBS_DIR / "locales"
        expected_by_lang = {
            lang: json.loads(
                (locales_dir / f"{lang}.json").read_text(encoding="utf-8")
            )
            for lang in echo_i18n.SUPPORTED_LANGS
        }

        cases = [
            ("fr-FR", "fr"),
            ("en-US", "en"),
            ("es-ES", "es"),
            ("de-DE", "de"),
            ("it-IT", "it"),
            ("pt-BR", "pt"),
            ("ja-JP", "en"),
        ]
        for req_lang, target_lang in cases:
            resp = handler(req_lang)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(
                resp.headers.get("cache-control"),
                "no-store, no-cache, must-revalidate, max-age=0",
            )
            payload = json.loads(resp.body.decode("utf-8"))
            self.assertTrue(
                any(k.startswith("echo.") for k in payload),
                f"Clés echo.* absentes pour {req_lang}",
            )
            self.assertEqual(
                payload["echo.common.cancel"],
                expected_by_lang[target_lang]["echo.common.cancel"],
            )
            self.assertEqual(
                payload["echo.tabs.codex"],
                expected_by_lang[target_lang]["echo.tabs.codex"],
            )

        long_tag = "fr-FR" + ("-" + "x" * 40)
        resp_long = handler(long_tag)
        self.assertEqual(resp_long.status_code, 200)
        self.assertEqual(
            resp_long.headers.get("cache-control"),
            "no-store, no-cache, must-revalidate, max-age=0",
        )
        payload_long = json.loads(resp_long.body.decode("utf-8"))
        self.assertEqual(
            payload_long["echo.common.cancel"],
            expected_by_lang["fr"]["echo.common.cancel"],
        )

    def test_main_mounts_i18n_router(self) -> None:
        content = _MAIN_PATH.read_text(encoding="utf-8")
        self.assertIn("i18n as echo_i18n_router", content)
        self.assertIn(
            '(echo_i18n_router.router, "/echo/v1/i18n"',
            content,
        )

    def test_stack_echo_bunkerweb_bypass_includes_i18n(self) -> None:
        content = _STACK_YML_PATH.read_text(encoding="utf-8")
        bypass_lines = [
            line
            for line in content.splitlines()
            if "CUSTOM_CONF_SERVER_HTTP_bypass" in line
        ]
        self.assertTrue(bypass_lines)
        bypass_cfg = "\n".join(bypass_lines)
        self.assertIn("api/(version|config)", bypass_cfg)
        self.assertRegex(bypass_cfg, r"echo/v1/(?:i18n|\([^)]*i18n[^)]*\))/")

    def test_stack_echo_bunkerweb_mapcache_preserves_upstream_cache_control(
        self,
    ) -> None:
        content = _STACK_YML_PATH.read_text(encoding="utf-8")
        mapcache_lines = [
            line
            for line in content.splitlines()
            if "CUSTOM_CONF_HTTP_mapcache" in line
        ]
        self.assertTrue(mapcache_lines)
        mapcache_cfg = "\n".join(mapcache_lines)
        self.assertIn("default $$upstream_http_cache_control;", mapcache_cfg)
        self.assertNotIn('default \\"\\"', mapcache_cfg)
        self.assertIn("~*text/html", mapcache_cfg)
        self.assertIn(
            "no-store, no-cache, must-revalidate, max-age=0", mapcache_cfg
        )

    def test_frontend_i18n_hook_and_pt_fallback(self) -> None:
        content = _FE_I18N_PATH.read_text(encoding="utf-8")
        self.assertIn("loadEchoCatalog", content)
        self.assertIn("/echo/v1/i18n/", content)
        self.assertIn("cache: 'no-store'", content)
        self.assertIn("try", content)
        self.assertIn("catch", content)
        self.assertIn("pt: ['pt-PT', 'en-US']", content)
        self.assertIn("catalogCache", content)
        self.assertIn("...activeCatalog", content)

    def test_apis_echo_accept_language(self) -> None:
        index_txt = (_ECHO_APIS_DIR / "index.ts").read_text(encoding="utf-8")
        self.assertIn("buildEchoHeaders", index_txt)
        self.assertIn("echoFetchBlob", index_txt)
        self.assertGreaterEqual(index_txt.count("Accept-Language"), 2)

        for fname in (
            "index.ts",
            "channels.ts",
            "chat_actions.ts",
            "llm_auth.ts",
        ):
            txt = (_ECHO_APIS_DIR / fname).read_text(encoding="utf-8")
            self.assertIsNone(
                _HARDCODED_FR_ERR_RE.search(txt),
                f"defaultError FR hardcodé détecté dans {fname}",
            )

    def test_webui_banners_multilang(self) -> None:
        banners = json.loads(_BANNERS_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(banners, list)
        self.assertTrue(banners)
        for banner in banners:
            self.assertEqual(banner.get("type"), "info")
            self.assertTrue(str(banner.get("content", "")).strip())
            i18n_map = banner.get("i18n")
            self.assertIsInstance(i18n_map, dict)
            for lang in echo_i18n.SUPPORTED_LANGS:
                self.assertIn(lang, i18n_map)
                entry = i18n_map[lang]
                self.assertTrue(str(entry.get("content", "")).strip())

    def test_no_hardcoded_fr_locale_or_html_lang(self) -> None:
        offenses: list[str] = []
        for dirpath, dirnames, filenames in os.walk(_WEBUI_SRC_DIR):
            dirnames[:] = [
                d
                for d in dirnames
                if d not in _IGNORED_DIRS and d != "locales"
            ]
            for fname in filenames:
                if not fname.endswith((".svelte", ".ts", ".html")):
                    continue
                fpath = Path(dirpath) / fname
                txt = fpath.read_text(encoding="utf-8", errors="replace")
                rel = fpath.relative_to(REPO_ROOT).as_posix()
                if _LOCALE_FR_RE.search(txt):
                    offenses.append(f"toLocale*(fr-FR) dans {rel}")
                if '<html lang="fr">' in txt:
                    offenses.append(f'<html lang="fr"> dans {rel}')
        self.assertEqual(offenses, [], f"Occurrences FR : {offenses}")

    def test_all_literal_echo_keys_in_webui_src_exist_in_fr(self) -> None:
        fr_path = LIBS_DIR / "locales" / "fr.json"
        fr_catalog = json.loads(fr_path.read_text(encoding="utf-8"))
        missing: list[str] = []

        non_i18n_echo_literals = frozenset({"echo.keybindings.v7", "echo.custom.key"})
        for dirpath, dirnames, filenames in os.walk(_WEBUI_SRC_DIR):
            dirnames[:] = [
                d
                for d in dirnames
                if d not in _IGNORED_DIRS and d not in ("locales", "__tests__")
            ]
            for fname in filenames:
                if not fname.endswith((".svelte", ".ts")) or fname.endswith(".test.ts"):
                    continue
                fpath = Path(dirpath) / fname
                txt = fpath.read_text(encoding="utf-8", errors="replace")
                rel = fpath.relative_to(REPO_ROOT).as_posix()
                for match in _LITERAL_KEY_RE.finditer(txt):
                    key = match.group(1)
                    if key in non_i18n_echo_literals:
                        continue
                    if key not in fr_catalog:
                        missing.append(f"{rel}: {key}")

        self.assertEqual(
            missing,
            [],
            f"Clés echo.* littérales absentes de fr.json : {missing}",
        )


UTF8_BOM = b"\xef\xbb\xbf"


EXPECTED_LANGS = ("fr", "en", "es", "de", "it", "pt")


PLUGIN_DIRS = (
    "10-owui-pipes",
    "11-owui-filters",
    "12-owui-tools",
    "13-owui-actions",
    "15-owui-events",
)


def _is_basemodel_subclass(class_node: ast.ClassDef) -> bool:
    for base in class_node.bases:
        if isinstance(base, ast.Name) and base.id == "BaseModel":
            return True
        if isinstance(base, ast.Attribute) and base.attr == "BaseModel":
            return True
    return False


def _is_hidden_field(ann_node: ast.AnnAssign) -> bool:
    value = ann_node.value
    if not isinstance(value, ast.Call):
        return False
    for kw in value.keywords:
        if (
            kw.arg == "hidden"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
        ):
            return True
        if kw.arg == "json_schema_extra" and isinstance(kw.value, ast.Dict):
            for k, v in zip(kw.value.keys, kw.value.values):
                if (
                    isinstance(k, ast.Constant)
                    and k.value == "hidden"
                    and isinstance(v, ast.Constant)
                    and v.value is True
                ):
                    return True
    return False


def _extract_plugin_valves(
    plugin_path: pathlib.Path,
) -> tuple[list[str], list[str], list[str], list[str]]:
    source = plugin_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(plugin_path))
    valves_visible: list[str] = []
    valves_hidden: list[str] = []
    user_valves_visible: list[str] = []
    user_valves_hidden: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        if node.name not in ("Valves", "UserValves"):
            continue
        if not _is_basemodel_subclass(node):
            continue
        is_user = node.name == "UserValves"
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign):
                continue
            if not isinstance(stmt.target, ast.Name):
                continue
            field_name = stmt.target.id
            hidden = _is_hidden_field(stmt)
            if is_user:
                target = user_valves_hidden if hidden else user_valves_visible
            else:
                target = valves_hidden if hidden else valves_visible
            target.append(field_name)

    return (
        valves_visible,
        valves_hidden,
        user_valves_visible,
        user_valves_hidden,
    )


def _load_bootstrap_i18n_builder():
    bootstrap_path = (
        REPO_ROOT
        / "16-docker-echo-webui"
        / "backend"
        / "echo_server"
        / "echo"
        / "bootstrap.py"
    )
    source = bootstrap_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(bootstrap_path))
    selected: list[ast.stmt] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "_OWUI_I18N_PREFIX"
                ):
                    selected.append(stmt)
                    break
        elif (
            isinstance(stmt, ast.FunctionDef)
            and stmt.name == "_build_plugins_i18n_index"
        ):
            selected.append(stmt)

    libs_path = str(REPO_ROOT / "14-owui-libs")

    def ensure_echo_sys_path() -> None:
        if libs_path not in sys.path:
            sys.path.insert(0, libs_path)

    namespace = {
        "ensure_echo_sys_path": ensure_echo_sys_path,
        "log": logging.getLogger("test"),
    }
    module_ast = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module_ast)
    exec(compile(module_ast, str(bootstrap_path), "exec"), namespace)
    return namespace["_build_plugins_i18n_index"]


class _ToolMetaSchema(BaseModel):
    model_config = ConfigDict(extra="allow")
    description: str | None = None
    manifest: dict | None = None
    has_user_valves: bool | None = None
    i18n: dict[str, dict[str, str]] | None = None


class _FunctionMetaSchema(BaseModel):
    model_config = ConfigDict(extra="allow")
    description: str | None = None
    manifest: dict | None = None
    has_valves: bool | None = None


class TestI18nOwuiValves(unittest.TestCase):
    """Validation suite for OWUI model/plugin/valves i18n."""

    def test_model_config_has_6_lang_i18n(self) -> None:
        config_path = REPO_ROOT / "01-config" / "model-config.json"
        raw = config_path.read_bytes()
        self.assertFalse(raw.startswith(UTF8_BOM))
        self.assertNotIn(b"\r\n", raw)

        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data.get("name"), "Écho")
        meta = data.get("meta", {})
        self.assertEqual(meta.get("description"), "ECHO - Orchestrator")

        i18n = meta.get("i18n")
        self.assertIsInstance(i18n, dict)
        self.assertEqual(set(i18n.keys()), set(EXPECTED_LANGS))
        for lang in EXPECTED_LANGS:
            entry = i18n[lang]
            self.assertIsInstance(entry, dict)
            desc = entry.get("description")
            self.assertIsInstance(desc, str)
            self.assertTrue(desc.strip(), f"Empty description for {lang}")

    def test_all_visible_plugins_valves_and_user_valves_covered_in_catalog(
        self,
    ) -> None:
        fr_path = REPO_ROOT / "14-owui-libs" / "locales" / "fr.json"
        catalog = json.loads(fr_path.read_text(encoding="utf-8"))

        plugin_files = sorted(
            p
            for d in PLUGIN_DIRS
            for p in (REPO_ROOT / d).glob("*.py")
            if p.is_file() and not p.name.startswith("_")
        )
        self.assertGreaterEqual(len(plugin_files), 30)

        hidden_prefixes: list[str] = []
        for plugin_path in plugin_files:
            pid = plugin_path.stem
            for suffix in ("name", "description"):
                key = f"echo.owui.{pid}.{suffix}"
                val = catalog.get(key)
                self.assertIsInstance(val, str, f"Missing key {key}")
                self.assertTrue(val.strip(), f"Empty value for {key}")

            v_vis, v_hid, uv_vis, uv_hid = _extract_plugin_valves(plugin_path)
            for field in v_vis:
                for attr in ("title", "description"):
                    key = f"echo.owui.{pid}.valves.{field}.{attr}"
                    val = catalog.get(key)
                    self.assertIsInstance(val, str, f"Missing key {key}")
                    self.assertTrue(val.strip(), f"Empty value for {key}")
            for field in uv_vis:
                for attr in ("title", "description"):
                    key = f"echo.owui.{pid}.user_valves.{field}.{attr}"
                    val = catalog.get(key)
                    self.assertIsInstance(val, str, f"Missing key {key}")
                    self.assertTrue(val.strip(), f"Empty value for {key}")
            for field in v_hid:
                hidden_prefixes.append(f"echo.owui.{pid}.valves.{field}.")
            for field in uv_hid:
                hidden_prefixes.append(
                    f"echo.owui.{pid}.user_valves.{field}."
                )

        for enum_key in (
            "echo.owui.navigation_engine_tool.user_valves."
            "BROWSER_MODE.enum.mobile",
            "echo.owui.navigation_engine_tool.user_valves."
            "BROWSER_MODE.enum.desktop",
        ):
            val = catalog.get(enum_key)
            self.assertIsInstance(val, str, f"Missing key {enum_key}")
            self.assertTrue(val.strip(), f"Empty value for {enum_key}")

        owui_keys = [
            k for k in catalog.keys() if k.startswith("echo.owui.")
        ]
        for key in owui_keys:
            self.assertNotIn(".priority.", key)
            for prefix in hidden_prefixes:
                self.assertFalse(
                    key.startswith(prefix),
                    f"Hidden field exposed in catalog: {key}",
                )

    def test_bootstrap_build_plugins_i18n_index_and_pydantic_models(
        self,
    ) -> None:
        build_index = _load_bootstrap_i18n_builder()
        index = build_index()

        plugin_ids = sorted(
            p.stem
            for d in PLUGIN_DIRS
            for p in (REPO_ROOT / d).glob("*.py")
            if p.is_file() and not p.name.startswith("_")
        )
        self.assertEqual(len(plugin_ids), 30)
        self.assertTrue(set(plugin_ids).issubset(set(index.keys())))

        for pid in plugin_ids:
            lang_map = index[pid]
            self.assertEqual(set(lang_map.keys()), set(EXPECTED_LANGS))
            for lang, entries in lang_map.items():
                self.assertIsInstance(entries, dict)
                self.assertTrue(entries, f"Empty entries for {pid}:{lang}")
                for meta_key, val in entries.items():
                    self.assertIsInstance(val, str)
                    self.assertTrue(
                        val.strip(),
                        f"Empty translation {pid}:{lang}:{meta_key}",
                    )

        orch_i18n = index["echo_orchestrator"]
        for lang in EXPECTED_LANGS:
            entries = orch_i18n[lang]
            for req in (
                "name",
                "description",
                "valves.DEBUG_MODE.title",
                "valves.DEBUG_MODE.description",
            ):
                self.assertIn(req, entries)
            uv_fields = {
                k.split(".")[1]
                for k in entries
                if k.startswith("user_valves.")
            }
            self.assertEqual(len(uv_fields), 5)
            for field in uv_fields:
                self.assertIn(f"user_valves.{field}.title", entries)
                self.assertIn(f"user_valves.{field}.description", entries)

        tool_ids = sorted(
            p.stem
            for p in (REPO_ROOT / "12-owui-tools").glob("*.py")
            if p.is_file() and not p.name.startswith("_")
        )
        for tid in tool_ids:
            t_meta = _ToolMetaSchema(
                description="desc",
                manifest={},
                has_user_valves=True,
                i18n=index.get(tid) or None,
            )
            self.assertEqual(t_meta.model_dump()["i18n"], index[tid])
        self.assertIsNone(_ToolMetaSchema(i18n=None).i18n)

        func_ids = [pid for pid in plugin_ids if pid not in tool_ids]
        for fid in func_ids:
            f_meta = _FunctionMetaSchema(
                description="desc",
                manifest={},
                has_valves=True,
                i18n=index[fid],
            )
            self.assertEqual(f_meta.model_dump()["i18n"], index[fid])


if __name__ == "__main__":
    unittest.main()
