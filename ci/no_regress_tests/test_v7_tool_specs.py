# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests V7-05 — echo_tool_specs (SD2.1)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Parité OpenAPI 19 fichiers / 82 méthodes @echo_tool, binding closures, Valves SSOT, hot-reload st_mtime_ns et gardes AST/FIFO.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-05 (SD2.1) — Création suite anti-régression : parité snapshot diff nul 19/82, edge cases Pydantic v2, binding/coercition/guard/load_tools_for_turn, Valves SSOT Fernet, non-régression format_model_status_display et gardes AST/FIFO.

from __future__ import annotations

import ast
import base64
import contextvars
import copy
import inspect
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Literal, Optional, Union, get_type_hints
import unittest

from pydantic import BaseModel, Field, create_model
from pydantic.fields import FieldInfo

try:
    from fastapi import HTTPException
except ImportError:  # pragma: no cover
    HTTPException = None  # type: ignore[assignment,misc]

from _test_isolation import ModuleIsolationGuard, REPO_ROOT

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    echo_tool_specs.clear_tool_module_cache()
    _ISOLATION_GUARD.restore()


class _NestedTitleSubModel(BaseModel):
    title: str = Field(..., description="Titre métier")
    tags: Optional[list[str]] = None

LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
V6_TOOLS_UTILS_PATH = (
    REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "utils" / "tools.py"
)
ECHO_TOOL_SPECS_PATH = LIBS_DIR / "echo_tool_specs.py"
AUDIT_KISS_PATH = REPO_ROOT / "ci" / "audit_kiss_ssot.py"
SELF_TEST_PATH = Path(__file__).resolve()

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_host_store  # noqa: E402
import echo_tool_specs  # noqa: E402

EXPECTED_TOOL_FILES_COUNT = 19
EXPECTED_TOOL_METHODS_COUNT = 82
EXPECTED_BUSINESS_TITLE_TOOLS = (
    "search_show_maps",
    "delegate_to_new_chat",
    "manage_ui_calendar",
)
FORBIDDEN_V7_IMPORT_PREFIXES = ("open_webui", "langchain", "langchain_core", "sqlalchemy")
FIFO_MAX_ENTRIES = 5
HEADER_VERSION_RE = re.compile(r"(?m)^version:\s*(\d+\.\d+\.\d+\.\d+)\s*$")
HISTORY_ENTRY_RE = re.compile(r"(?m)^#\s*(\d+\.\d+\.\d+\.\d+):")
SPDX_MARKER = "SPDX-License-Identifier: Apache-2.0"

REQUIRED_NAMED_CONSTANTS = (
    "TOOL_MAGIC_PARAM_PREFIX",
    "TOOL_PRIVATE_ATTR_PREFIX",
    "TOOL_SELF_PARAM_NAME",
    "TOOL_EXTRA_PARAM_NAMES",
    "TOOL_ECHO_META_ATTRS",
    "TOOL_RUNTIME_MODULE_PREFIX",
    "TOOL_CLASS_NAME",
    "TOOL_VALVES_CLASS_NAME",
    "TOOL_USER_VALVES_CLASS_NAME",
    "TOOL_ENV_ENABLE_TOOLS",
    "TOOL_ENV_BYPASS_ADMIN_ACCESS",
    "TOOL_ENV_PLUGIN_ROOT",
    "TOOL_ENV_TOOLS_DIR",
    "TOOL_HTTP_FORBIDDEN_STATUS",
    "TOOL_HTTP_BAD_REQUEST_STATUS",
    "TOOL_DISABLED_DETAIL",
    "TOOL_REST_PARAM_RE",
    "TOOL_REST_STOP_RE",
    "TOOL_REST_SPLIT_RE",
    "TOOL_FRONTMATTER_RE",
    "TOOL_SAFE_ID_RE",
)


def _strip_schema_titles(node: Any) -> Any:
    """Retire la métadonnée 'title' sur chaque nœud de schéma sans toucher aux propriétés métier."""
    if isinstance(node, list):
        return [_strip_schema_titles(item) for item in node]
    if not isinstance(node, dict):
        return node
    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key == "title":
            continue
        if key == "properties" and isinstance(value, dict):
            cleaned[key] = {
                prop_name: _strip_schema_titles(prop_val)
                for prop_name, prop_val in value.items()
            }
        else:
            cleaned[key] = _strip_schema_titles(value)
    return cleaned


def _deref_schema(
    node: Any,
    defs: dict[str, Any],
    *,
    _depth: int = 0,
    _seen: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(node, list):
        return [_deref_schema(item, defs, _depth=_depth + 1, _seen=_seen) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node and _depth < 32:
        ref = node["$ref"]
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            def_name = ref[len("#/$defs/"):]
            if def_name in defs and def_name not in _seen:
                target = _deref_schema(
                    copy.deepcopy(defs[def_name]),
                    defs,
                    _depth=_depth + 1,
                    _seen=_seen | {def_name},
                )
                if isinstance(target, dict):
                    merged = copy.deepcopy(target)
                    for key, value in node.items():
                        if key != "$ref" and key not in merged:
                            merged[key] = _deref_schema(
                                value, defs, _depth=_depth + 1, _seen=_seen
                            )
                    return merged
    return {
        key: _deref_schema(val, defs, _depth=_depth + 1, _seen=_seen)
        for key, val in node.items()
        if key != "$ref"
    }


def _load_v6_pure_oracle() -> dict[str, Any]:
    """Extrait par AST les fonctions pures exactes de open_webui/utils/tools.py (V6)."""
    target_names = {
        "parse_description",
        "parse_docstring",
        "clean_properties",
        "clean_openai_tool_schema",
        "get_functions_from_tool",
    }
    source = V6_TOOLS_UTILS_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(V6_TOOLS_UTILS_PATH))
    selected_nodes = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in target_names
    ]
    found_names = {node.name for node in selected_nodes}
    if found_names != target_names:
        raise AssertionError(
            f"Fonctions oracle V6 manquantes: {sorted(target_names - found_names)}"
        )

    module_ast = ast.Module(body=selected_nodes, type_ignores=[])
    namespace: dict[str, Any] = {
        "re": re,
        "copy": copy,
        "inspect": inspect,
        "Callable": Any,
        "Any": Any,
    }
    exec(compile(module_ast, str(V6_TOOLS_UTILS_PATH), "exec"), namespace)
    return namespace


def _build_v6_oracle_specs(tool_instance: object, oracle_ns: dict[str, Any]) -> list[dict[str, Any]]:
    """Construit les specs V6 post-filtre get_tools() (not k.startswith('__'))."""
    parse_description = oracle_ns["parse_description"]
    parse_docstring = oracle_ns["parse_docstring"]
    clean_openai_tool_schema = oracle_ns["clean_openai_tool_schema"]
    get_functions_from_tool = oracle_ns["get_functions_from_tool"]

    def _normalize_str_types(node: Any) -> Any:
        if isinstance(node, list):
            return [_normalize_str_types(item) for item in node]
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "type" and v == "str":
                out[k] = "string"
            elif k == "properties" and isinstance(v, dict):
                out[k] = {pk: _normalize_str_types(pv) for pk, pv in v.items()}
            else:
                out[k] = _normalize_str_types(v)
        return out

    specs: list[dict[str, Any]] = []
    for func in get_functions_from_tool(tool_instance):
        sig = inspect.signature(func)
        try:
            type_hints = get_type_hints(func)
        except Exception:
            try:
                type_hints = get_type_hints(getattr(func, "__wrapped__", func))
            except Exception:
                type_hints = {}

        func_desc = parse_description(func.__doc__)
        param_descs = parse_docstring(func.__doc__)
        field_defs: dict[str, Any] = {}
        for name, param in sig.parameters.items():
            if name == "self" or name.startswith("__"):
                continue
            if name in type_hints:
                hint = type_hints[name]
            elif (
                param.annotation is not inspect.Parameter.empty
                and not isinstance(param.annotation, str)
            ):
                hint = param.annotation
            else:
                hint = Any
            default = param.default if param.default is not inspect.Parameter.empty else ...
            p_desc = param_descs.get(name)
            if isinstance(default, FieldInfo):
                if p_desc and not default.description:
                    fi = FieldInfo.merge_field_infos(default, Field(description=p_desc))
                else:
                    fi = copy.copy(default)
                field_defs[name] = (hint, fi)
            elif p_desc:
                field_defs[name] = (hint, Field(default, description=p_desc))
            else:
                field_defs[name] = (hint, default)

        model = create_model(func.__name__, **field_defs)
        model.__doc__ = func_desc
        raw_schema = model.model_json_schema()
        defs = raw_schema.pop("$defs", {})
        resolved = _strip_schema_titles(_deref_schema(raw_schema, defs))
        parameters: dict[str, Any] = {
            "type": resolved.get("type", "object"),
            "properties": resolved.get("properties", {}),
        }
        if resolved.get("required"):
            parameters["required"] = list(resolved["required"])
        spec = {
            "name": model.__name__,
            "description": (model.__doc__ or "").strip()
            or str(resolved.get("description") or "").strip(),
            "parameters": parameters,
        }
        cleaned = _normalize_str_types(clean_openai_tool_schema(spec))
        specs.append(cleaned)
    return specs


def _walk_schema_forbidden_tokens(
    node: Any,
    *,
    in_properties_map: bool = False,
    path: str = "",
) -> list[str]:
    issues: list[str] = []
    if isinstance(node, list):
        for idx, item in enumerate(node):
            issues.extend(
                _walk_schema_forbidden_tokens(
                    item, in_properties_map=False, path=f"{path}[{idx}]"
                )
            )
        return issues
    if not isinstance(node, dict):
        return issues

    if in_properties_map:
        for prop_name, prop_schema in node.items():
            if prop_name.startswith("__"):
                issues.append(f"{path}.{prop_name}: magic param leaked")
            issues.extend(
                _walk_schema_forbidden_tokens(
                    prop_schema, in_properties_map=False, path=f"{path}.{prop_name}"
                )
            )
        return issues

    for key, value in node.items():
        cur_path = f"{path}.{key}" if path else key
        if key in ("$defs", "$ref", "title"):
            issues.append(f"{cur_path}: forbidden metadata key")
        if key == "default" and value is None:
            issues.append(f"{cur_path}: default None leaked")
        if key == "type" and value == "str":
            issues.append(f"{cur_path}: unnormalized type 'str'")
        if key == "properties" and isinstance(value, dict):
            issues.extend(
                _walk_schema_forbidden_tokens(value, in_properties_map=True, path=cur_path)
            )
        else:
            issues.extend(
                _walk_schema_forbidden_tokens(value, in_properties_map=False, path=cur_path)
            )
    return issues


class _EnvRestoreMixin:
    """Sauvegarde et restaure proprement os.environ et le cache disque."""

    def _set_env_vars(self, updates: dict[str, Optional[str]]) -> None:
        previous = {key: os.environ.get(key) for key in updates}
        for key, value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

        def _restore() -> None:
            for key, old_val in previous.items():
                if old_val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_val

        self.addCleanup(_restore)  # type: ignore[attr-defined]


class TestV7ToolSpecsParity(unittest.TestCase):
    """Bloc 1 — Parité Snapshot JSON OpenAPI 19 fichiers / 82 méthodes @echo_tool."""

    def setUp(self) -> None:
        echo_tool_specs.clear_tool_module_cache()

    def tearDown(self) -> None:
        echo_tool_specs.clear_tool_module_cache()

    def test_parity_19_files_82_methods_zero_diff_vs_v6_oracle(self) -> None:
        tool_files = sorted(TOOLS_DIR.glob("*.py"))
        self.assertEqual(len(tool_files), EXPECTED_TOOL_FILES_COUNT)

        oracle_ns = _load_v6_oracle_ns()
        total_methods = 0
        all_specs_by_name: dict[str, dict[str, Any]] = {}
        wrapped_for_echo_core: list[dict[str, Any]] = []

        for tool_path in tool_files:
            tool_id = tool_path.stem
            loaded = echo_tool_specs.load_tool_module_from_disk(
                tool_id, tools_dir=TOOLS_DIR
            )
            self.assertIsNotNone(loaded, f"Échec chargement {tool_id}")
            instance, _frontmatter, _module, _content, reloaded = loaded
            self.assertTrue(reloaded)
            self.assertIsNotNone(instance, f"Classe Tools absente dans {tool_id}")

            v7_specs = echo_tool_specs.get_tool_specs(instance)
            v6_specs = _build_v6_oracle_specs(instance, oracle_ns)
            self.assertEqual(len(v7_specs), len(v6_specs), f"Nombre specs divergent pour {tool_id}")

            for v7_spec, v6_spec in zip(v7_specs, v6_specs):
                total_methods += 1
                fn_name = v7_spec["name"]
                self.assertEqual(
                    v7_spec,
                    v6_spec,
                    f"Diff JSON non nul sur {tool_id}.{fn_name}",
                )
                issues = _walk_schema_forbidden_tokens(v7_spec)
                self.assertEqual(
                    issues,
                    [],
                    f"Tokens interdits dans {tool_id}.{fn_name}: {issues}",
                )
                all_specs_by_name[fn_name] = v7_spec
                wrapped_for_echo_core.append({"type": "function", "function": v7_spec})

        self.assertEqual(total_methods, EXPECTED_TOOL_METHODS_COUNT)

        # Propriétés métier littéralement nommées "title" préservées.
        for tool_name in EXPECTED_BUSINESS_TITLE_TOOLS:
            self.assertIn(tool_name, all_specs_by_name)
            props = all_specs_by_name[tool_name]["parameters"]["properties"]
            self.assertIn(
                "title",
                props,
                f"Propriété métier 'title' supprimée à tort dans {tool_name}",
            )

        self.assertIn("manage_tasks", all_specs_by_name)
        manage_tasks_props = all_specs_by_name["manage_tasks"]["parameters"]["properties"]
        tasks_schema = manage_tasks_props.get("tasks", {})
        items_props = (tasks_schema.get("items") or {}).get("properties") or {}
        if not items_props and "anyOf" in tasks_schema:
            for branch in tasks_schema["anyOf"]:
                if isinstance(branch, dict) and branch.get("type") == "array":
                    items_props = (branch.get("items") or {}).get("properties") or {}
                    break
        for item_field in ("id", "content", "status"):
            self.assertIn(
                item_field,
                items_props,
                f"Champ '{item_field}' de TaskInputItem perdu après déréférencement $defs/$ref dans manage_tasks",
            )

        # Compatibilité aval avec echo_core.convert_owui_tools.
        import echo_core

        converted = echo_core.convert_owui_tools(wrapped_for_echo_core)
        self.assertIsNotNone(converted)
        self.assertTrue(len(converted) > 0)


def _load_v6_oracle_ns() -> dict[str, Any]:
    return _load_v6_pure_oracle()


class TestV7ToolSpecsEdgeCases(unittest.TestCase):
    """Bloc 2 — Edge cases extraction OpenAPI Pydantic v2 / Python 3.14."""

    def test_parse_description_and_parse_docstring(self) -> None:
        doc = (
            "Ligne principale.\n"
            "Suite description.\n"
            ":param query: Requête utilisateur\n"
            "multi-ligne.\n"
            ":param __user__: Ignoré.\n"
            ":param limit: Nombre max.\n"
            ":return: Résultat JSON.\n"
        )
        self.assertEqual(
            echo_tool_specs.parse_description(doc),
            "Ligne principale.\nSuite description.",
        )
        parsed = echo_tool_specs.parse_docstring(doc)
        self.assertEqual(parsed["query"], "Requête utilisateur\nmulti-ligne.")
        self.assertEqual(parsed["limit"], "Nombre max.")
        self.assertNotIn("__user__", parsed)
        self.assertEqual(echo_tool_specs.parse_description(None), "")
        self.assertEqual(echo_tool_specs.parse_docstring(None), {})

    def test_field_info_merge_without_type_error(self) -> None:
        def fn_with_fields(
            alpha: str = Field("a", description="Desc Field native"),
            beta: str = Field("b"),
            __user__: Optional[dict[str, Any]] = None,
        ) -> str:
            """
            Test fusion FieldInfo.
            :param alpha: Desc reST qui ne doit pas écraser Field.description.
            :param beta: Desc reST injectée car Field.description vide.
            :param __user__: Exclu.
            """
            return f"{alpha}:{beta}"

        model = echo_tool_specs.convert_function_to_pydantic_model(fn_with_fields)
        spec = echo_tool_specs.clean_openai_tool_schema(
            echo_tool_specs.convert_pydantic_model_to_openai_function_spec(model)
        )
        props = spec["parameters"]["properties"]
        self.assertNotIn("__user__", props)
        self.assertEqual(props["alpha"]["description"], "Desc Field native")
        self.assertEqual(props["beta"]["description"], "Desc reST injectée car Field.description vide.")

    def test_nested_models_business_title_and_complex_types(self) -> None:
        def complex_fn(
            item: Optional[_NestedTitleSubModel] = None,
            value: Union[str, int] = "x",
            mode: Literal["fast", "deep"] = "fast",
            note: Optional[str] = None,
            extra: Optional[dict[str, Any]] = None,
            items: Optional[list[str]] = None,
        ) -> None:
            """Schéma complexe."""

        spec = echo_tool_specs.get_builtin_tool_spec(complex_fn)
        self.assertEqual(_walk_schema_forbidden_tokens(spec), [])
        props = spec["parameters"]["properties"]
        self.assertIn("title", props["item"]["properties"])
        self.assertEqual(props["item"]["properties"]["title"]["description"], "Titre métier")
        self.assertIn("anyOf", props["value"])
        self.assertEqual(props["mode"]["enum"], ["fast", "deep"])
        self.assertNotIn("default", props["note"])
        self.assertEqual(props["extra"]["type"], "object")
        self.assertEqual(props["items"]["type"], "array")

    def test_unresolved_type_hint_does_not_crash(self) -> None:
        def broken_hint(x: "NonExistentForwardRefType") -> str:  # type: ignore[name-defined]  # noqa: F821
            """Annotation non résolue."""
            return str(x)

        spec = echo_tool_specs.get_builtin_tool_spec(broken_hint)
        self.assertEqual(spec["name"], "broken_hint")
        self.assertIn("x", spec["parameters"]["properties"])

    def test_builtin_tool_spec_cache_returns_copy(self) -> None:
        def sample_fn(text: str) -> str:
            """Echo simple."""
            return text

        spec_a = echo_tool_specs.get_builtin_tool_spec(sample_fn)
        spec_a["parameters"]["properties"]["text"]["description"] = "MUTATED"
        spec_b = echo_tool_specs.get_builtin_tool_spec(sample_fn)
        self.assertNotEqual(
            spec_b["parameters"]["properties"]["text"].get("description"),
            "MUTATED",
        )


class TestV7ToolSpecsBindingAndLoader(unittest.IsolatedAsyncioTestCase, _EnvRestoreMixin):
    """Bloc 3 — Binding closures, coercition, garde active, loader disque et load_tools_for_turn."""

    def setUp(self) -> None:
        echo_tool_specs.clear_tool_module_cache()

    def tearDown(self) -> None:
        echo_tool_specs.clear_tool_module_cache()

    async def test_bind_callable_keywords_mutation_and_meta_attrs(self) -> None:
        async def my_tool(
            query: str,
            __user__: Optional[dict[str, Any]] = None,
            __chat_id__: str = "",
        ) -> dict[str, Any]:
            """Outil async."""
            return {"query": query, "user": __user__, "chat_id": __chat_id__}

        my_tool.__echo_on_demand__ = True  # type: ignore[attr-defined]
        my_tool.__echo_pack_id__ = "pack_test"  # type: ignore[attr-defined]
        my_tool.__echo_response_schema__ = {"type": "object"}  # type: ignore[attr-defined]

        bound = echo_tool_specs.bind_tool_callable(
            my_tool,
            {"__user__": {"id": "u1"}, "__chat_id__": "c1", "__unused__": "ignored"},
        )
        self.assertIs(bound.__function__, my_tool)
        self.assertIs(bound.keywords, bound.__extra_params__)
        self.assertNotIn("__unused__", bound.__extra_params__)
        self.assertEqual(list(inspect.signature(bound).parameters.keys()), ["query"])
        self.assertTrue(getattr(bound, "__echo_on_demand__"))
        self.assertEqual(getattr(bound, "__echo_pack_id__"), "pack_test")
        self.assertEqual(getattr(bound, "__echo_response_schema__"), {"type": "object"})

        res1 = await bound(query="hello")
        self.assertEqual(res1["chat_id"], "c1")

        # Simule echo_subagent_hub.register_chat_tools (mutation in-place de keywords).
        bound.keywords["__chat_id__"] = "c2_updated"
        res2 = await bound(query="world")
        self.assertEqual(res2["chat_id"], "c2_updated")

        # Alias async V6.
        aliased = await echo_tool_specs.get_async_tool_function_and_apply_extra_params(
            my_tool, {"__chat_id__": "c3"}
        )
        res3 = await aliased(query="alias")
        self.assertEqual(res3["chat_id"], "c3")

    async def test_sync_tool_runs_in_thread_with_contextvar(self) -> None:
        cv: contextvars.ContextVar[str] = contextvars.ContextVar("echo_test_cv", default="unset")
        main_tid = threading.get_ident()

        def sync_probe(label: str, __chat_id__: str = "") -> tuple[int, str, str]:
            """Probe synchrone."""
            return (threading.get_ident(), cv.get(), f"{label}:{__chat_id__}")

        cv.set("ctx_propagated")
        bound = echo_tool_specs.bind_tool_callable(sync_probe, {"__chat_id__": "cid"})
        worker_tid, seen_cv, combined = await bound(label="ok")
        self.assertNotEqual(worker_tid, main_tid)
        self.assertEqual(seen_cv, "ctx_propagated")
        self.assertEqual(combined, "ok:cid")

        # Vérifie aussi l'outil sync réel context_gauge.get_context_load.
        loaded = echo_tool_specs.load_tool_module_from_disk(
            "context_gauge", tools_dir=TOOLS_DIR
        )
        self.assertIsNotNone(loaded)
        cg_instance = loaded[0]
        self.assertFalse(inspect.iscoroutinefunction(cg_instance.get_context_load))
        bound_cg = echo_tool_specs.bind_tool_callable(cg_instance.get_context_load, {})
        self.assertTrue(inspect.iscoroutinefunction(bound_cg))

    def test_coerce_tool_kwargs(self) -> None:
        def typed_fn(
            count: int,
            opt_count: Optional[int] = None,
            label: str = "",
            opt_label: Optional[str] = None,
            flag: bool = False,
        ) -> None:
            pass

        sig = inspect.signature(typed_fn)
        hints = get_type_hints(typed_fn)
        raw = {
            "count": "42",
            "opt_count": "7",
            "label": 123,
            "opt_label": 3.5,
            "flag": True,
        }
        coerced = echo_tool_specs.coerce_tool_kwargs(raw, sig, hints)
        self.assertEqual(coerced["count"], 42)
        self.assertEqual(coerced["opt_count"], 7)
        self.assertEqual(coerced["label"], "123")
        self.assertEqual(coerced["opt_label"], "3.5")
        self.assertIs(coerced["flag"], True)
        # bool ne doit pas être converti en str même sur annotation str.
        def str_fn(val: str) -> None:
            pass

        coerced_bool = echo_tool_specs.coerce_tool_kwargs(
            {"val": True}, inspect.signature(str_fn), get_type_hints(str_fn)
        )
        self.assertIs(coerced_bool["val"], True)
        # Entrée non mutée.
        self.assertEqual(raw["count"], "42")

    async def test_guard_and_rebind_tool_callable(self) -> None:
        state = {"active": True}

        async def check_active(_tool_id: str) -> bool:
            return state["active"]

        async def echo_fn(text: str, __chat_id__: str = "") -> str:
            return f"{text}@{__chat_id__}"

        bound = echo_tool_specs.bind_tool_callable(echo_fn, {"__chat_id__": "c1"})
        guarded = echo_tool_specs.guard_tool_enabled(
            "t_guard", bound, is_active_checker=check_active
        )
        self.assertEqual(await guarded(text="hi"), "hi@c1")

        rebound = await echo_tool_specs.get_updated_tool_function(
            guarded, {"__chat_id__": "c2"}
        )
        self.assertEqual(getattr(rebound, "__tool_id__"), "t_guard")
        self.assertEqual(await rebound(text="yo"), "yo@c2")

        state["active"] = False
        expected_exc = HTTPException if HTTPException is not None else PermissionError
        with self.assertRaises(expected_exc) as ctx:
            await rebound(text="blocked")
        if HTTPException is not None:
            self.assertEqual(ctx.exception.status_code, echo_tool_specs.TOOL_HTTP_FORBIDDEN_STATUS)

    def test_disk_loader_hot_reload_frontmatter_and_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            tool_file = tmp_path / "hot_sample.py"
            tool_file.write_text(
                '"""\n'
                "title: Hot Sample\n"
                "version: 1.0.0\n"
                '"""\n'
                "class Tools:\n"
                "    def version(self) -> str:\n"
                '        """Version."""\n'
                '        return "v1"\n',
                encoding="utf-8",
            )
            res1 = echo_tool_specs.load_tool_module_from_disk(
                "hot_sample", tools_dir=tmp_path
            )
            self.assertIsNotNone(res1)
            inst1, fm1, _mod1, _content1, reloaded1 = res1
            self.assertTrue(reloaded1)
            self.assertEqual(fm1["title"], "Hot Sample")
            self.assertEqual(fm1["version"], "1.0.0")
            self.assertEqual(inst1.version(), "v1")

            res2 = echo_tool_specs.load_tool_module_from_disk(
                "hot_sample", tools_dir=tmp_path
            )
            self.assertFalse(res2[4])

            tool_file.write_text(
                '"""\n'
                "title: Hot Sample\n"
                "version: 2.0.0\n"
                '"""\n'
                "class Tools:\n"
                "    def version(self) -> str:\n"
                '        """Version."""\n'
                '        return "v2"\n',
                encoding="utf-8",
            )
            future_ns = time.time_ns() + 2_000_000_000
            os.utime(tool_file, ns=(future_ns, future_ns))

            res3 = echo_tool_specs.load_tool_module_from_disk(
                "hot_sample", tools_dir=tmp_path
            )
            self.assertTrue(res3[4])
            self.assertEqual(res3[1]["version"], "2.0.0")
            self.assertEqual(res3[0].version(), "v2")

            # Rejet path traversal.
            self.assertIsNone(
                echo_tool_specs.resolve_tool_path("../evil", tools_dir=tmp_path)
            )
            self.assertIsNone(
                echo_tool_specs.resolve_tool_path("sub/tool", tools_dir=tmp_path)
            )

    async def test_load_tools_for_turn_acl_valves_collision_and_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            db_path = tmp_path / "webui.db"
            tools_dir = tmp_path / "tools"
            tools_dir.mkdir()

            secret_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
            self._set_env_vars(
                {
                    "ECHO_WEBUI_DB_PATH": str(db_path),
                    "DATA_DIR": str(tmp_path),
                    "ECHO_TOOLS_DIR": str(tools_dir),
                    "WEBUI_SECRET_KEY": secret_key,
                    "ENABLE_VALVE_ENCRYPTION": "true",
                    "ENABLE_TOOLS": "true",
                    "BYPASS_ADMIN_ACCESS_CONTROL": "true",
                }
            )
            echo_host_store.ensure_webui_db_schema(str(db_path))

            owner = await echo_host_store.HostUsers.insert_new_user(
                id="u_owner", name="Owner", email="owner@example.com", role="user"
            )
            other = await echo_host_store.HostUsers.insert_new_user(
                id="u_other", name="Other", email="other@example.com", role="user"
            )
            admin = await echo_host_store.HostUsers.insert_new_user(
                id="u_admin", name="Admin", email="admin@example.com", role="admin"
            )

            tool_src_a = (
                "from pydantic import BaseModel\n"
                "class Tools:\n"
                "    class Valves(BaseModel):\n"
                '        api_token: str = ""\n'
                "    class UserValves(BaseModel):\n"
                '        locale: str = "en"\n'
                "    def __init__(self):\n"
                "        self.valves = self.Valves()\n"
                "        self.citation = True\n"
                "    async def ping(self, msg: str, __user__: dict = None) -> dict:\n"
                '        """Ping A.\n'
                "        :param msg: Message.\n"
                '        """\n'
                "        uv = (__user__ or {}).get('valves')\n"
                '        return {"src": "A", "msg": msg, "token": self.valves.api_token, "locale": uv.locale if uv else None}\n'
            )
            tool_src_b = (
                "class Tools:\n"
                "    async def ping(self, msg: str) -> dict:\n"
                '        """Ping B."""\n'
                '        return {"src": "B", "msg": msg}\n'
            )
            (tools_dir / "tool_a.py").write_text(tool_src_a, encoding="utf-8")
            (tools_dir / "tool_b.py").write_text(tool_src_b, encoding="utf-8")

            await echo_host_store.HostTools.insert_new_tool(
                user_id=owner.id,
                form_data={"id": "tool_a", "name": "Tool A", "content": tool_src_a, "meta": {}},
                specs=[],
            )
            await echo_host_store.HostTools.insert_new_tool(
                user_id=owner.id,
                form_data={"id": "tool_b", "name": "Tool B", "content": tool_src_b, "meta": {}},
                specs=[],
            )
            await echo_host_store.HostTools.update_tool_valves_by_id(
                "tool_a", {"api_token": "secret-tok-123"}
            )
            await echo_host_store.HostTools.update_user_valves_by_id_and_user_id(
                "tool_a", owner.id, {"locale": "fr"}
            )

            # ENABLE_TOOLS=false -> {}.
            self.assertEqual(
                await echo_tool_specs.load_tools_for_turn(
                    ["tool_a"], owner, {"__user__": {"id": owner.id}}, enable_tools=False
                ),
                {},
            )

            # Autre utilisateur sans grant -> refus.
            self.assertEqual(
                await echo_tool_specs.load_tools_for_turn(
                    ["tool_a"], other, {"__user__": {"id": other.id}}
                ),
                {},
            )

            # Admin avec BYPASS_ADMIN_ACCESS_CONTROL=true -> autorisé.
            admin_tools = await echo_tool_specs.get_tools(
                None, ["tool_a"], admin, {"__user__": {"id": admin.id}}
            )
            self.assertIn("ping", admin_tools)
            self.assertTrue(admin_tools["ping"]["metadata"]["citation"])
            admin_res = await admin_tools["ping"]["callable"](msg="adm")
            self.assertEqual(admin_res["token"], "secret-tok-123")
            self.assertEqual(admin_res["locale"], "en")

            # Owner -> hydratation Valves + UserValves + collision tool_b_ping.
            owner_tools = await echo_tool_specs.load_tools_for_turn(
                ["tool_a", "tool_b"], owner, {"__user__": {"id": owner.id}}
            )
            self.assertIn("ping", owner_tools)
            self.assertIn("tool_b_ping", owner_tools)
            owner_res = await owner_tools["ping"]["callable"](msg="own")
            self.assertEqual(owner_res["token"], "secret-tok-123")
            self.assertEqual(owner_res["locale"], "fr")
            b_res = await owner_tools["tool_b_ping"]["callable"](msg="b")
            self.assertEqual(b_res["src"], "B")

            # Grant explicite read -> accès accordé à other.
            await echo_host_store.HostAccessGrants.grant_access(
                resource_type="tool",
                resource_id="tool_a",
                principal_type="user",
                principal_id=other.id,
                permission="read",
            )
            granted_tools = await echo_tool_specs.load_tools_for_turn(
                ["tool_a"], other, {"__user__": {"id": other.id}}
            )
            self.assertIn("ping", granted_tools)


class TestV7ToolSpecsValvesAndGuards(unittest.TestCase, _EnvRestoreMixin):
    """Bloc 4 (Valves SSOT), Bloc 5 (F-D2-20) & Bloc 6 (Gardes AST/Constantes/FIFO)."""

    def test_valves_ssot_identity_and_fernet_roundtrip(self) -> None:
        self.assertIs(echo_tool_specs.encrypt_valves, echo_host_store.encrypt_valves)
        self.assertIs(echo_tool_specs.decrypt_valves, echo_host_store.decrypt_valves)

        payload = {"api_key": "k-écho", "max_retries": 3}
        valid_44 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        cases = [
            ("short-secret-key", True, True),
            (valid_44, True, True),
            ("!" * 44, True, True),
            (valid_44, False, False),
        ]
        for secret, enc_enabled, expect_encrypted in cases:
            self._set_env_vars(
                {
                    "WEBUI_SECRET_KEY": secret,
                    "ENABLE_VALVE_ENCRYPTION": "true" if enc_enabled else "false",
                }
            )
            encoded = echo_tool_specs.encrypt_valves(payload)
            if expect_encrypted:
                self.assertIsInstance(encoded, str)
                self.assertNotIn("k-écho", encoded)
            else:
                self.assertEqual(encoded, payload)
            self.assertEqual(echo_tool_specs.decrypt_valves(encoded), payload)

    def test_validate_valves_and_resolve_dynamic_options(self) -> None:
        class DummyTool:
            class Valves(BaseModel):
                required_name: str
                count: int = 1
                static_choice: str = Field(
                    "a",
                    json_schema_extra={"input": {"options": ["a", "b"]}},
                )
                dyn_user: str = Field(
                    "",
                    json_schema_extra={"input": {"options": "get_user_opts"}},
                )
                dyn_dunder: str = Field(
                    "",
                    json_schema_extra={"input": {"options": "get_dunder_opts"}},
                )

                @staticmethod
                def get_user_opts(user: Any = None) -> list[str]:
                    return [f"u:{getattr(user, 'id', 'none')}"]

                @staticmethod
                def get_dunder_opts(__user__: Any = None) -> list[str]:
                    return [f"du:{getattr(__user__, 'id', 'none')}"]

        # Valide.
        valid = echo_tool_specs.validate_valves(
            DummyTool(), {"required_name": "ok", "count": 5, "ignored": None}
        )
        self.assertEqual(valid, {"required_name": "ok", "count": 5})

        # Erreur missing tolérée (parité V6).
        missing_ok = echo_tool_specs.validate_valves(DummyTool(), {"count": 2})
        self.assertEqual(missing_ok, {"count": 2})

        # Type invalide -> HTTPException 400.
        expected_exc = HTTPException if HTTPException is not None else ValueError
        with self.assertRaises(expected_exc) as ctx:
            echo_tool_specs.validate_valves(
                DummyTool(), {"required_name": "ok", "count": "not-an-int"}
            )
        if HTTPException is not None:
            self.assertEqual(ctx.exception.status_code, echo_tool_specs.TOOL_HTTP_BAD_REQUEST_STATUS)

        # Résolution des options dynamiques sans muter le schéma source.
        schema = DummyTool.Valves.model_json_schema()
        resolved = echo_tool_specs.resolve_valves_schema_options(
            DummyTool.Valves, schema, user=SimpleNamespace(id="u42")
        )
        self.assertEqual(
            resolved["properties"]["static_choice"]["input"]["options"], ["a", "b"]
        )
        self.assertEqual(
            resolved["properties"]["dyn_user"]["input"]["options"], ["u:u42"]
        )
        self.assertEqual(
            resolved["properties"]["dyn_dunder"]["input"]["options"], ["du:u42"]
        )
        self.assertEqual(
            schema["properties"]["dyn_user"]["input"]["options"], "get_user_opts"
        )

    def test_format_model_status_display_non_regression(self) -> None:
        from engines.helpers import format_model_status_display

        fake_spec = SimpleNamespace(
            engine_id="openai-compat",
            short_name="OAI",
            model_selection_mode="dynamic",
            service_tiers=None,
        )
        fake_eng = SimpleNamespace(spec=fake_spec)
        fake_model_spec = SimpleNamespace(
            id="gpt-test-1",
            thinking_config=None,
            thinking_levels=(),
            supports_thinking=False,
        )

        class FakeRouter:
            def resolve_binding(self, _uid: str, _key: str, **_kwargs: Any) -> tuple[Any, Any, dict[str, Any]]:
                return (fake_eng, fake_model_spec, {})

        rendered = format_model_status_display(
            FakeRouter(), "u1", "MODEL_APOLLO", lang="fr"
        )
        self.assertIn("OAI - gpt-test-1", rendered)
        self.assertNotIn("open_webui", sys.modules)

    def test_ast_zero_forbidden_imports_and_named_constants(self) -> None:
        source = ECHO_TOOL_SPECS_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(ECHO_TOOL_SPECS_PATH))

        forbidden: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(FORBIDDEN_V7_IMPORT_PREFIXES):
                        forbidden.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.startswith(FORBIDDEN_V7_IMPORT_PREFIXES):
                    forbidden.append(node.module)
            elif isinstance(node, ast.Call):
                fn_name = None
                if isinstance(node.func, ast.Name):
                    fn_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    fn_name = node.func.attr
                if fn_name in ("__import__", "import_module") and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        if arg0.value.startswith(FORBIDDEN_V7_IMPORT_PREFIXES):
                            forbidden.append(f"{fn_name}({arg0.value})")

        self.assertEqual(forbidden, [], f"Imports interdits détectés: {forbidden}")
        self.assertIn(SPDX_MARKER, source)

        assigned_names = {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        missing_constants = [
            const_name
            for const_name in REQUIRED_NAMED_CONSTANTS
            if const_name not in assigned_names
        ]
        self.assertEqual(missing_constants, [], f"Constantes manquantes: {missing_constants}")

    def test_fifo_headers_and_versions_lot_v7_05(self) -> None:
        checked_paths = (
            ECHO_TOOL_SPECS_PATH,
            AUDIT_KISS_PATH,
            SELF_TEST_PATH,
        )
        for file_path in checked_paths:
            content = file_path.read_text(encoding="utf-8")
            self.assertIn(SPDX_MARKER, content, f"SPDX manquant dans {file_path}")

            ver_match = HEADER_VERSION_RE.search(content)
            self.assertIsNotNone(ver_match, f"version: manquante dans {file_path}")
            actual_version = ver_match.group(1)
            self.assertRegex(
                actual_version,
                r"^7\.0\.0\.\d+$",
                f"Version V7 invalide dans {file_path}: {actual_version!r}",
            )

            marker_idx = content.find("# Historique des versions :")
            self.assertNotEqual(marker_idx, -1, f"Historique manquant dans {file_path}")
            hist_block: list[str] = []
            for line in content[marker_idx:].splitlines()[1:]:
                if not line.startswith("#"):
                    break
                match = HISTORY_ENTRY_RE.match(line)
                if match:
                    hist_block.append(match.group(1))

            self.assertGreaterEqual(len(hist_block), 1, f"Historique vide dans {file_path}")
            self.assertLessEqual(
                len(hist_block),
                FIFO_MAX_ENTRIES,
                f"Historique > {FIFO_MAX_ENTRIES} entrées dans {file_path}: {hist_block}",
            )
            self.assertEqual(
                hist_block[0],
                actual_version,
                f"1re entrée historique != version dans {file_path}: {hist_block}",
            )


if __name__ == "__main__":
    unittest.main()
