# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Tool Packs (@echo_tool, filtrage, compaction) et budget schémas OpenAPI/Gemini."""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
import copy
import inspect
from typing import Any, get_type_hints
from pydantic import create_model

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import ensure_open_webui_stubs as _shared_ensure_open_webui_stubs, load_module_from_path as _load_module_from_path_local  # noqa: E402
import echo_channels  # noqa: E402
import echo_constants  # noqa: E402
import echo_core  # noqa: E402
import echo_crypto  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()
_LOADED_TOOLS_MODULES: list = []


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    _ensure_open_webui_stubs_local()
    _LOADED_TOOLS_MODULES.clear()
    for py_file in sorted(TOOLS_DIR.glob("*.py")):
        mod_name = f"budget_tool_{py_file.stem}"
        _LOADED_TOOLS_MODULES.append(_load_module_from_path_local(mod_name, py_file))


def tearDownModule() -> None:
    _LOADED_TOOLS_MODULES.clear()
    _ISOLATION_GUARD.restore()


def _ensure_open_webui_stubs_local() -> None:
    """Installe des stubs open_webui.* minimaux pour generalist_tools.py."""
    _shared_ensure_open_webui_stubs(
        pydantic_task_item=True,
        async_builtin_noop=True,
        saved_chat_id_checks_local=True,
    )


def _extract_echo_tool_call(node: ast.AST) -> ast.Call | None:
    for dec in getattr(node, "decorator_list", []):
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Name)
            and dec.func.id == "echo_tool"
        ):
            return dec
    return None


def _make_raw_spec(name: str, desc: str = "desc") -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    }


def _make_activate_spec() -> dict:
    return {
        "type": "function",
        "function": {
            "name": echo_constants.ECHO_ACTIVATE_TOOL_PACKS_NAME,
            "description": "Active un ou plusieurs packs d'outils.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pack_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    }
                },
                "required": ["pack_ids"],
            },
        },
    }


class TestToolPacksAst(unittest.TestCase):
    """Vérifie la décoration AST des 19 fichiers 12-owui-tools/*.py."""

    def test_all_19_files_pack_and_on_demand_ast(self) -> None:
        py_files = sorted(TOOLS_DIR.glob("*.py"))
        self.assertEqual(len(py_files), 19)

        declared_packs: set[str] = set()
        initial_count = 0
        on_demand_count = 0
        activatable_packs: set[str] = set()

        for py_file in py_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            pack_val = None
            for stmt in tree.body:
                if isinstance(stmt, ast.Assign):
                    for tgt in stmt.targets:
                        if (
                            isinstance(tgt, ast.Name)
                            and tgt.id == "ECHO_TOOL_PACK"
                            and isinstance(stmt.value, ast.Constant)
                            and isinstance(stmt.value.value, str)
                        ):
                            pack_val = stmt.value.value
            self.assertIsNotNone(
                pack_val,
                f"ECHO_TOOL_PACK manquant dans {py_file.name}",
            )
            self.assertIn(
                pack_val,
                echo_constants.ECHO_TOOL_PACKS,
                f"ECHO_TOOL_PACK invalide '{pack_val}' dans {py_file.name}",
            )
            declared_packs.add(pack_val)

            for node in ast.walk(tree):
                if not isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    continue
                is_echo = any(
                    (isinstance(d, ast.Name) and d.id == "echo_tool")
                    or (
                        isinstance(d, ast.Call)
                        and isinstance(d.func, ast.Name)
                        and d.func.id == "echo_tool"
                    )
                    for d in node.decorator_list
                )
                if not is_echo:
                    continue
                call = _extract_echo_tool_call(node)
                self.assertIsNotNone(
                    call,
                    f"@echo_tool sans appel sur {py_file.name}:{node.name}",
                )
                kw = {k.arg: k.value for k in call.keywords if k.arg}
                self.assertIn(
                    "on_demand",
                    kw,
                    f"on_demand manquant sur {py_file.name}:{node.name}",
                )
                od_node = kw["on_demand"]
                self.assertIsInstance(od_node, ast.Constant)
                self.assertIsInstance(od_node.value, bool)
                if od_node.value:
                    on_demand_count += 1
                    activatable_packs.add(pack_val)
                else:
                    initial_count += 1

        self.assertEqual(declared_packs, set(echo_constants.ECHO_TOOL_PACKS))
        self.assertEqual(initial_count, 36)
        self.assertEqual(on_demand_count, 46)
        self.assertEqual(initial_count + on_demand_count, 82)
        self.assertEqual(len(activatable_packs), 12)
        self.assertNotIn("api", activatable_packs)
        self.assertNotIn("api", echo_constants.ECHO_TOOL_PACKS)


class TestEchoToolDecoratorValidation(unittest.TestCase):
    """Vérifie la résolution et validation de pack_id dans @echo_tool."""

    def test_unknown_pack_id_raises(self) -> None:
        with self.assertRaises(ValueError):

            @echo_core.echo_tool(pack_id="pack_inexistant")
            def dummy_tool() -> dict:
                return echo_core.wrap_tool_output(text="ok")

    def test_runtime_owui_module_without_pack_raises(self) -> None:
        mod_name = "echo_runtime_tool_missing_pack_test"
        mod = types.ModuleType(mod_name)
        sys.modules[mod_name] = mod
        try:
            def fn() -> dict:
                return echo_core.wrap_tool_output(text="ok")

            fn.__module__ = mod_name
            with self.assertRaises(ValueError):
                echo_core.echo_tool(fn)
        finally:
            sys.modules.pop(mod_name, None)

    def test_bare_decorator_outside_owui_tools_defaults(self) -> None:
        @echo_core.echo_tool
        def local_helper() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        self.assertIsNone(getattr(local_helper, "__echo_pack_id__", "ERR"))
        self.assertFalse(getattr(local_helper, "__echo_on_demand__", True))


class TestToolPacksFilteringAndConversion(unittest.TestCase):
    """Vérifie filter_tools_by_active_packs et convert_owui_tools."""

    def setUp(self) -> None:
        @echo_core.echo_tool(pack_id="generalist", on_demand=False)
        def manage_tasks() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="generalist", on_demand=False)
        def activate_tool_packs() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="files", on_demand=True)
        def get_file_metadata() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="visual", on_demand=True)
        def generate_image() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="maps", on_demand=True)
        def search_show_maps() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="n8n", on_demand=True)
        def manage_n8n_workflow() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        self.tools_dict = {
            "manage_tasks": {"callable": manage_tasks},
            "activate_tool_packs": {"callable": activate_tool_packs},
            "get_file_metadata": {"callable": get_file_metadata},
            "generate_image": {"callable": generate_image},
            "search_show_maps": {"callable": search_show_maps},
            "manage_n8n_workflow": {"callable": manage_n8n_workflow},
        }
        self.raw_tools = [
            _make_raw_spec("manage_tasks"),
            _make_activate_spec(),
            _make_raw_spec("external_mcp_tool"),
            _make_raw_spec("get_file_metadata"),
            _make_raw_spec("generate_image"),
            _make_raw_spec("search_show_maps"),
            _make_raw_spec("manage_n8n_workflow"),
        ]

    def _names(self, items: list[dict]) -> list[str]:
        return [i["function"]["name"] for i in items]

    def test_filter_preserves_prefix_and_appends_active_order(self) -> None:
        base = echo_core.filter_tools_by_active_packs(
            self.raw_tools, self.tools_dict, []
        )
        self.assertEqual(
            self._names(base),
            ["manage_tasks", "activate_tool_packs", "external_mcp_tool"],
        )

        with_n8n = echo_core.filter_tools_by_active_packs(
            self.raw_tools, self.tools_dict, ["n8n", "files"]
        )
        self.assertEqual(
            self._names(with_n8n),
            [
                "manage_tasks",
                "activate_tool_packs",
                "external_mcp_tool",
                "manage_n8n_workflow",
                "get_file_metadata",
            ],
        )
        # Stabilité du préfixe KV-Cache : préfixe initial identique
        self.assertEqual(with_n8n[:3], base)

    def test_convert_owui_tools_dynamic_enum_and_channels(self) -> None:
        converted = echo_core.convert_owui_tools(
            self.raw_tools[:2],
            tools_dict=self.tools_dict,
            active_packs=["files"],
        )
        decls = converted[0]["functionDeclarations"]
        act = next(d for d in decls if d["name"] == "activate_tool_packs")
        p_info = act["parameters"]["properties"]["pack_ids"]
        self.assertEqual(
            p_info["items"]["enum"],
            ["files", "maps", "n8n", "visual"],
        )
        self.assertIn("- files:", p_info["description"])
        self.assertIn("[actif]", p_info["description"])

        # Canal echo_0 : conserve files, maps & visual parmi activables
        tok0 = echo_channels.ECHO_CHANNEL_CONTEXT.set({"role": "echo_0"})
        try:
            conv0 = echo_core.convert_owui_tools(
                self.raw_tools[:2],
                tools_dict=self.tools_dict,
                active_packs=[],
            )
            act0 = next(
                d
                for d in conv0[0]["functionDeclarations"]
                if d["name"] == "activate_tool_packs"
            )
            self.assertEqual(
                act0["parameters"]["properties"]["pack_ids"]["items"]["enum"],
                ["files", "maps", "visual"],
            )
        finally:
            echo_channels.ECHO_CHANNEL_CONTEXT.reset(tok0)

        # Canal echo_partner : conserve uniquement maps parmi activables
        tokp = echo_channels.ECHO_CHANNEL_CONTEXT.set(
            {"role": "echo_partner"}
        )
        try:
            convp = echo_core.convert_owui_tools(
                [
                    _make_raw_spec("tool_advisor"),
                    _make_activate_spec(),
                ],
                tools_dict=self.tools_dict,
                active_packs=[],
            )
            actp = next(
                d
                for d in convp[0]["functionDeclarations"]
                if d["name"] == "activate_tool_packs"
            )
            self.assertEqual(
                actp["parameters"]["properties"]["pack_ids"]["items"]["enum"],
                ["maps"],
            )

            # Aucun pack activable -> activate_tool_packs retiré
            conv_empty = echo_core.convert_owui_tools(
                [_make_raw_spec("tool_advisor"), _make_activate_spec()],
                tools_dict={"manage_tasks": self.tools_dict["manage_tasks"]},
                active_packs=[],
            )
            names_empty = [
                d["name"] for d in conv_empty[0]["functionDeclarations"]
            ]
            self.assertNotIn("activate_tool_packs", names_empty)
        finally:
            echo_channels.ECHO_CHANNEL_CONTEXT.reset(tokp)


class TestActivateToolPacksAndCompactionPrune(
    unittest.IsolatedAsyncioTestCase
):
    """Tests E2E de activate_tool_packs et purge post-compaction."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.users_root = self._tmp.name
        self.uid = "user_packs_e2e"
        self.cid = "chat_packs_e2e"
        self._patches = [
            mock.patch.object(
                echo_constants, "ECHO_USERS_ROOT", self.users_root
            ),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(
                echo_state_manager, "ECHO_USERS_ROOT", self.users_root
            ),
        ]
        for p in self._patches:
            p.start()
        echo_crypto._SCOPED_KEY_CACHE.clear()
        echo_db_schema.ensure_db(
            echo_paths.get_echo_session_db_path(self.uid, self.cid),
            echo_db_schema.DB_KIND_SESSION,
        )
        self.state = echo_state_manager.EchoStateManager(
            user_id=self.uid, chat_id=self.cid
        )
        self.gen_mod = _load_module_from_path_local(
            "echo_test_generalist_packs",
            TOOLS_DIR / "generalist_tools.py",
        )
        self.tools = self.gen_mod.Tools()

    def tearDown(self) -> None:
        echo_crypto._SCOPED_KEY_CACHE.clear()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    async def test_activate_tool_packs_e2e_and_allowlists(self) -> None:
        self.assertIn(
            "activate_tool_packs", echo_constants.DELEGATE_AGENT_BLACKLIST
        )
        self.assertIn(
            "activate_tool_packs", echo_channels.ECHO0_ALLOWED_TOOLS
        )
        self.assertEqual(len(echo_channels.ECHO0_ALLOWED_TOOLS), 33)
        self.assertIn(
            "activate_tool_packs", echo_channels.PARTNER_ALLOWED_TOOLS
        )
        self.assertEqual(len(echo_channels.PARTNER_ALLOWED_TOOLS), 10)

        @echo_core.echo_tool(pack_id="n8n", on_demand=True)
        def manage_n8n_workflow() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="browser", on_demand=True)
        def delegate_web_browsing() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        @echo_core.echo_tool(pack_id="memory", on_demand=False)
        def search_sessions_context() -> dict:
            return echo_core.wrap_tool_output(text="ok")

        fake_tools_dict = {
            "manage_n8n_workflow": {
                "callable": manage_n8n_workflow,
                "spec": {"description": "Gérer les workflows N8N.\nDétails."},
            },
            "delegate_web_browsing": {
                "callable": delegate_web_browsing,
                "spec": {"description": "Navigation autonome."},
            },
            "search_sessions_context": {
                "callable": search_sessions_context,
                "spec": {"description": "Chercher dans la mémoire."},
            },
        }
        user = {"id": self.uid}
        meta = {"chat_id": self.cid}

        with mock.patch(
            "echo_subagent_hub.get_chat_tools", return_value=fake_tools_dict
        ):
            res1 = await self.tools.activate_tool_packs(
                ["n8n"], __user__=user, __metadata__=meta
            )
            st1 = res1["status"]
            self.assertEqual(st1["status"], "success")
            self.assertEqual(st1["active_packs"], ["n8n"])
            self.assertIn("manage_n8n_workflow", st1["unlocked_tools"])

            # Idempotent + append-only
            res2 = await self.tools.activate_tool_packs(
                ["n8n", "browser"], __user__=user, __metadata__=meta
            )
            st2 = res2["status"]
            self.assertEqual(st2["newly_activated"], ["browser"])
            self.assertEqual(st2["already_active"], ["n8n"])
            self.assertEqual(st2["active_packs"], ["n8n", "browser"])

            raw_saved = self.state.get_session_setting(
                echo_constants.ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY
            )
            self.assertEqual(json.loads(raw_saved), ["n8n", "browser"])

            # Rejet pack inconnu et pack 100% initial
            res_err = await self.tools.activate_tool_packs(
                ["unknown_pack", "memory"], __user__=user, __metadata__=meta
            )
            st_err = res_err["status"]
            self.assertEqual(st_err["status"], "error")
            self.assertEqual(st_err["error_code"], "invalid_pack_id")
            self.assertEqual(st_err["invalid_packs"], ["unknown_pack"])
            self.assertEqual(st_err["unavailable_packs"], ["memory"])

    def test_prune_inactive_tool_packs_after_compaction(self) -> None:
        self.state.save_session_setting(
            echo_constants.ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY,
            json.dumps(["n8n", "browser", "desktop"]),
        )
        self.state.save_message_shadow(
            "msg_head",
            self.cid,
            "assistant",
            [
                {
                    "parts": [
                        {
                            "functionCall": {
                                "name": "manage_n8n_workflow",
                                "args": {},
                            }
                        }
                    ]
                }
            ],
        )
        self.state.save_message_shadow(
            "msg_tail",
            self.cid,
            "assistant",
            [
                {
                    "parts": [
                        {
                            "functionCall": {
                                "name": "delegate_web_browsing",
                                "args": {},
                            }
                        },
                        {
                            "functionCall": {
                                "name": "activate_tool_packs",
                                "args": {"pack_ids": ["desktop"]},
                            }
                        },
                    ]
                }
            ],
        )

        turns = [
            {
                "messages": [
                    {"role": "user", "id": "u1"},
                    {"role": "assistant", "id": "msg_head"},
                ]
            },
            {
                "messages": [
                    {"role": "user", "id": "u2"},
                    {"role": "assistant", "id": "msg_tail"},
                ]
            },
        ]
        tool_to_pack = {
            "manage_n8n_workflow": "n8n",
            "delegate_web_browsing": "browser",
            "observe_desktop": "desktop",
        }
        prune_fn = (
            echo_core.EchoCompactionEngine
            ._prune_inactive_tool_packs_after_compaction
        )
        kept = prune_fn(
            turns[1:], self.state, self.cid, tool_to_pack=tool_to_pack
        )
        self.assertEqual(kept, ["browser", "desktop"])
        saved = self.state.get_session_setting(
            echo_constants.ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY
        )
        self.assertEqual(json.loads(saved), ["browser", "desktop"])


def _ensure_open_webui_stubs() -> None:
    """Installe des stubs minimaux open_webui.* hors conteneur Docker."""
    _shared_ensure_open_webui_stubs(
        pydantic_task_item=True,
        async_builtin_noop=True,
        saved_chat_id_checks_local=True,
    )


def _inline_json_schema_refs(node: Any, defs: dict) -> Any:
    if isinstance(node, list):
        return [_inline_json_schema_refs(item, defs) for item in node]
    if not isinstance(node, dict):
        return node
    out = copy.deepcopy(node)
    if "$ref" in out:
        ref_key = out.pop("$ref").split("/")[-1]
        if ref_key in defs:
            resolved = _inline_json_schema_refs(defs[ref_key], defs)
            for k, v in out.items():
                resolved.setdefault(k, v)
            out = resolved
    if "anyOf" in out:
        non_null = [
            t
            for t in out["anyOf"]
            if not (isinstance(t, dict) and t.get("type") == "null")
        ]
        if len(non_null) == 1:
            picked = _inline_json_schema_refs(non_null[0], defs)
            del out["anyOf"]
            out.update(picked)
        else:
            out["anyOf"] = [
                _inline_json_schema_refs(t, defs) for t in non_null
            ]
    if "properties" in out and isinstance(out["properties"], dict):
        out["properties"] = {
            k: _inline_json_schema_refs(v, defs)
            for k, v in out["properties"].items()
        }
    if "items" in out and isinstance(out["items"], dict):
        out["items"] = _inline_json_schema_refs(out["items"], defs)
    return out


def _clean_gemini_schema(schema: dict, allowed_keys: set) -> dict:
    if not isinstance(schema, dict):
        return schema
    for k in [key for key in list(schema.keys()) if key not in allowed_keys]:
        schema.pop(k, None)
    if "properties" in schema and isinstance(schema["properties"], dict):
        for v in schema["properties"].values():
            _clean_gemini_schema(v, allowed_keys)
    if "items" in schema and isinstance(schema["items"], dict):
        _clean_gemini_schema(schema["items"], allowed_keys)
    return schema


def _build_cleaned_tool_spec(
    method, allowed_keys: set
) -> dict:
    raw_fn = getattr(method, "__wrapped__", method)
    hints = get_type_hints(raw_fn)
    sig = inspect.signature(raw_fn)
    fields = {}
    for pname, param in sig.parameters.items():
        if pname == "self" or (
            pname.startswith("__") and pname.endswith("__")
        ):
            continue
        ann = hints.get(pname, Any)
        default = (
            param.default
            if param.default is not inspect.Parameter.empty
            else ...
        )
        fields[pname] = (ann, default)
    model_cls = create_model(raw_fn.__name__, **fields)
    raw_json_schema = model_cls.model_json_schema()
    defs = raw_json_schema.pop("$defs", {})
    inlined = _inline_json_schema_refs(raw_json_schema, defs)
    params = _clean_gemini_schema(inlined, allowed_keys)
    doc = inspect.getdoc(raw_fn) or ""
    return {
        "type": "function",
        "function": {
            "name": raw_fn.__name__,
            "description": doc,
            "parameters": params,
        },
    }


def _is_echo_tool_decorator(dec: ast.expr) -> bool:
    if isinstance(dec, ast.Name) and dec.id == "echo_tool":
        return True
    if not isinstance(dec, ast.Call):
        return False
    return isinstance(dec.func, ast.Name) and dec.func.id == "echo_tool"


class TestToolSchemaBudget(unittest.TestCase):
    """Vérifie le budget de schéma, docstrings/Fields et packs 0-LLM."""

    def test_docstrings_and_field_descriptions_budget(self) -> None:
        py_files = sorted(TOOLS_DIR.glob("*.py"))
        self.assertEqual(len(py_files), 19)

        tool_count = 0
        wait_timer_doc = ""
        for py_file in py_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    continue
                if not any(
                    _is_echo_tool_decorator(d) for d in node.decorator_list
                ):
                    continue
                tool_count += 1
                doc = ast.get_docstring(node) or ""
                self.assertTrue(
                    doc.strip(),
                    f"Docstring vide sur {py_file.name}::{node.name}",
                )
                self.assertNotIn(
                    "\n",
                    doc,
                    f"Docstring multi-ligne sur {py_file.name}::{node.name}",
                )
                self.assertLessEqual(
                    len(doc),
                    180,
                    f"Docstring > 180 car. sur {py_file.name}::{node.name}",
                )
                if node.name == "wait_timer":
                    wait_timer_doc = doc

                args = node.args.args
                dflts = node.args.defaults
                pad = [None] * (len(args) - len(dflts)) + list(dflts)
                for arg, dflt in zip(args, pad):
                    if isinstance(dflt, ast.Call) and isinstance(
                        dflt.func, ast.Name
                    ):
                        if dflt.func.id != "Field":
                            continue
                        for kw in dflt.keywords:
                            if kw.arg == "description" and isinstance(
                                kw.value, ast.Constant
                            ):
                                desc = str(kw.value.value)
                                self.assertLessEqual(
                                    len(desc),
                                    80,
                                    f"Field > 80 car.: "
                                    f"{py_file.name}::{node.name}.{arg.arg}",
                                )

        self.assertEqual(tool_count, 82)
        self.assertIn("max 180s", wait_timer_doc)

    def test_initial_and_total_gemini_schema_budget(self) -> None:
        import echo_constants
        import echo_core

        allowed_keys = set(echo_constants.GEMINI_ALLOWED_SCHEMA_KEYS)
        all_specs = []
        tools_dict = {}

        for mod in _LOADED_TOOLS_MODULES:
            inst = mod.Tools()
            for attr_name in dir(inst):
                attr = getattr(inst, attr_name)
                if not callable(attr) or not hasattr(
                    attr, "__echo_on_demand__"
                ):
                    continue
                spec = _build_cleaned_tool_spec(attr, allowed_keys)
                all_specs.append(spec)
                tools_dict[attr_name] = {
                    "callable": attr,
                    "spec": spec["function"],
                }

        self.assertEqual(len(all_specs), 82)

        initial_raw = echo_core.filter_tools_by_active_packs(
            all_specs, tools_dict, active_packs=[]
        )
        initial_gemini = echo_core.convert_owui_tools(
            initial_raw,
            model_policy="AUTO:MODEL_ATHENA",
        )
        all_gemini = echo_core.convert_owui_tools(
            all_specs,
            model_policy="AUTO:MODEL_ATHENA",
        )

        initial_decls = initial_gemini[0]["functionDeclarations"]
        all_decls = all_gemini[0]["functionDeclarations"]
        self.assertEqual(len(initial_decls), 36)
        self.assertEqual(len(all_decls), 82)

        total_initial_chars = len(
            json.dumps(initial_gemini, ensure_ascii=False)
        )
        total_all_82_chars = len(json.dumps(all_gemini, ensure_ascii=False))

        self.assertLessEqual(
            total_initial_chars,
            echo_constants.ECHO_TOOLS_INITIAL_SCHEMA_BUDGET_CHARS,
        )
        self.assertLess(total_all_82_chars, 47092)

    def test_resolve_pack_recommendations_and_quickstarts(self) -> None:
        import echo_core
        from echo_tool_guides import EchoToolGuidesManager

        guides = EchoToolGuidesManager.load_all_guides(force_reload=True)
        self.assertEqual(len(guides), 14)

        tools_dict = {}
        on_demand_tools = []
        for mod in _LOADED_TOOLS_MODULES:
            inst = mod.Tools()
            for attr_name in dir(inst):
                attr = getattr(inst, attr_name)
                if callable(attr) and hasattr(attr, "__echo_on_demand__"):
                    tools_dict[attr_name] = {"callable": attr, "spec": {}}
                    if getattr(attr, "__echo_on_demand__", False):
                        on_demand_tools.append(attr_name)

        self.assertEqual(len(on_demand_tools), 46)
        for t_name in on_demand_tools:
            qs = EchoToolGuidesManager.get_tool_quickstart(t_name)
            self.assertTrue(qs, f"Quickstart manquant pour {t_name}")

        reg = echo_core.inspect_tools_pack_registry(tools_dict)
        self.assertEqual(len(reg["activatable_packs"]), 12)

        rec_n8n = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Déployer un workflow n8n en daemon ou oneshot",
            tools_dict=tools_dict,
        )
        self.assertTrue(rec_n8n)
        self.assertEqual(rec_n8n[0]["pack_id"], "n8n")

        rec_browser = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Naviguer avec Playwright et remplir un formulaire SPA",
            tools_dict=tools_dict,
        )
        self.assertTrue(rec_browser)
        self.assertEqual(rec_browser[0]["pack_id"], "browser")

        rec_desktop = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Observer l'écran d'un PC Windows distant appairé",
            tools_dict=tools_dict,
        )
        self.assertTrue(rec_desktop)
        self.assertEqual(rec_desktop[0]["pack_id"], "desktop")

        rec_mcp_vault = EchoToolGuidesManager.resolve_pack_recommendations(
            objective=(
                "Découvrir les outils d'un serveur MCP et lire les "
                "credentials dans le coffre vault"
            ),
            tools_dict=tools_dict,
        )
        rec_mv_ids = {r["pack_id"] for r in rec_mcp_vault}
        self.assertIn("mcp", rec_mv_ids)
        self.assertIn("vault", rec_mv_ids)

        rec_maps = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Tracer un itinéraire Google Maps en voiture",
            tools_dict=tools_dict,
        )
        self.assertTrue(rec_maps)
        self.assertEqual(rec_maps[0]["pack_id"], "maps")

        rec_web = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Actualités IA du jour",
            tools_dict=tools_dict,
        )
        self.assertEqual(rec_web, [])

        rec_excluded = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Déployer un workflow n8n en daemon",
            tools_dict=tools_dict,
            active_packs=["n8n"],
        )
        self.assertNotIn("n8n", [r["pack_id"] for r in rec_excluded])

        rec_gui_sandbox = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Application graphique GUI client-serveur Python Node Go en sandbox",
            tools_dict=tools_dict,
        )
        self.assertTrue(rec_gui_sandbox)
        self.assertEqual(rec_gui_sandbox[0]["pack_id"], "code_exec")

        rec_gui_no_sandbox = EchoToolGuidesManager.resolve_pack_recommendations(
            objective="Serveur web client-serveur GUI dans l'onglet Applications",
            tools_dict=tools_dict,
        )
        self.assertTrue(rec_gui_no_sandbox)
        self.assertEqual(rec_gui_no_sandbox[0]["pack_id"], "code_exec")

        resolved_gui = EchoToolGuidesManager.resolve_guides(
            objective="Application web GUI client-serveur en Go",
            exclude_auto_domains=None,
        )
        self.assertIn('domain_id="code_and_files"', resolved_gui)

        import echo_constants
        self.assertIn(
            "Applications",
            echo_constants.ECHO_TOOL_PACKS["code_exec"]["description"],
        )
        manage_sandbox_doc = tools_dict["manage_sandbox"]["callable"].__doc__ or ""
        self.assertIn("tool_advisor", manage_sandbox_doc)
        self.assertIn("echo_monitor", manage_sandbox_doc)
        self.assertIn(
            "tool_advisor",
            EchoToolGuidesManager.get_tool_quickstart("manage_sandbox"),
        )


if __name__ == "__main__":
    unittest.main()
