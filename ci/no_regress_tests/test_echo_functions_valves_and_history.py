# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires de la politique valves des fonctions ECHO (V7-16 : classes open_webui/models/functions.py couvertes par test_v7_host_store_daos_sd12b.py)."""

from __future__ import annotations

import ast
import re
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

class TestEchoFunctionsValvesPolicy(unittest.TestCase):
    """Vérifie la politique Valves des 11 fonctions ECHO sur disque et _has_visible_valves."""

    ECHO_FUNCTION_PATHS = (
        "10-owui-pipes/echo_orchestrator.py",
        "11-owui-filters/build_environment_domain.py",
        "11-owui-filters/codex_links_filter.py",
        "11-owui-filters/context_compaction_filter.py",
        "11-owui-filters/context_gauge_filter.py",
        "11-owui-filters/conversation_rag_filter.py",
        "11-owui-filters/new_context_filter.py",
        "11-owui-filters/user_native_context_filter.py",
        "11-owui-filters/window_manager_filter.py",
        "13-owui-actions/print_pdf_action.py",
        "15-owui-events/echo_chat_cloned_event.py",
    )

    PRIORITY_FILES = (
        "11-owui-filters/build_environment_domain.py",
        "11-owui-filters/codex_links_filter.py",
        "11-owui-filters/context_compaction_filter.py",
        "11-owui-filters/context_gauge_filter.py",
        "11-owui-filters/conversation_rag_filter.py",
        "11-owui-filters/new_context_filter.py",
        "11-owui-filters/user_native_context_filter.py",
        "11-owui-filters/window_manager_filter.py",
        "13-owui-actions/print_pdf_action.py",
    )

    JSON_SCHEMA_EXTRA_PRIORITY_FILES = (
        "11-owui-filters/codex_links_filter.py",
        "11-owui-filters/context_compaction_filter.py",
        "11-owui-filters/context_gauge_filter.py",
        "11-owui-filters/conversation_rag_filter.py",
        "11-owui-filters/user_native_context_filter.py",
        "11-owui-filters/window_manager_filter.py",
        "13-owui-actions/print_pdf_action.py",
    )

    REMOVED_VALVE_PATTERNS = (
        r"(?<!ECHO_)MAX_CONTEXT_SIZE",
        r"\bENABLE_CODEX_LINKS\b",
        r"\bshow_context_metrics\b",
        r"\bENABLE_CONVERSATION_RAG\b",
        r"\benable_window_manager\b",
        r"\bENABLE_CHAT_CLONING_SYNC\b",
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.has_visible_valves = staticmethod(cls._load_bootstrap_has_visible_valves())
        cls.default_max_office_mb = cls._load_constant_int(
            REPO_ROOT / "14-owui-libs" / "echo_constants.py",
            "DEFAULT_MAX_OFFICE_CONVERT_SIZE_MB",
        )

    @staticmethod
    def _load_bootstrap_has_visible_valves():
        bootstrap_path = BACKEND_DIR / "echo_server" / "echo" / "bootstrap.py"
        tree = ast.parse(bootstrap_path.read_text(encoding="utf-8"), filename=str(bootstrap_path))
        fn_node = next(
            (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_has_visible_valves"),
            None,
        )
        assert fn_node is not None, "_has_visible_valves introuvable dans bootstrap.py"
        mod_ast = ast.Module(body=[fn_node], type_ignores=[])
        ast.fix_missing_locations(mod_ast)
        ns: dict[str, Any] = {"Any": Any}
        exec(compile(mod_ast, str(bootstrap_path), "exec"), ns)
        return ns["_has_visible_valves"]

    @staticmethod
    def _load_constant_int(file_path: Path, name: str) -> int:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name:
                        return int(ast.literal_eval(node.value))
        raise AssertionError(f"Constante {name} introuvable dans {file_path}")

    def _find_valves_node(self, file_path: Path) -> ast.ClassDef | None:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        return next(
            (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "Valves"),
            None,
        )

    def _extract_valves_class(self, rel_path: str):
        file_path = REPO_ROOT / rel_path
        valves_node = self._find_valves_node(file_path)
        if valves_node is None:
            return None
        mod_ast = ast.Module(body=[valves_node], type_ignores=[])
        ast.fix_missing_locations(mod_ast)
        ns: dict[str, Any] = {
            "BaseModel": BaseModel,
            "Field": Field,
            "Optional": Optional,
            "Dict": Dict,
            "Any": Any,
            "DEFAULT_MAX_OFFICE_CONVERT_SIZE_MB": self.default_max_office_mb,
        }
        exec(compile(mod_ast, str(file_path), "exec"), ns)
        return ns["Valves"]

    def test_removed_valves_absent_from_source(self) -> None:
        for rel_path in self.ECHO_FUNCTION_PATHS:
            file_path = REPO_ROOT / rel_path
            self.assertTrue(file_path.is_file(), f"Fichier manquant : {file_path}")
            raw_content = file_path.read_text(encoding="utf-8")
            code_only = "\n".join(
                line for line in raw_content.splitlines() if not line.lstrip().startswith("#")
            )
            for pattern in self.REMOVED_VALVE_PATTERNS:
                matches = re.findall(pattern, code_only)
                self.assertEqual(
                    matches,
                    [],
                    f"Valve supprimée détectée dans {rel_path} (pattern {pattern}) : {matches}",
                )

    def test_echo_chat_cloned_event_has_no_valves_class(self) -> None:
        rel_path = "15-owui-events/echo_chat_cloned_event.py"
        valves_node = self._find_valves_node(REPO_ROOT / rel_path)
        self.assertIsNone(valves_node, f"{rel_path} ne doit plus définir de class Valves")
        self.assertFalse(self.has_visible_valves(types.SimpleNamespace()))

    def test_priority_fields_are_hidden_in_json_schema(self) -> None:
        for rel_path in self.PRIORITY_FILES:
            valves_cls = self._extract_valves_class(rel_path)
            self.assertIsNotNone(valves_cls, f"Valves manquante dans {rel_path}")
            schema = valves_cls.model_json_schema()
            props = schema.get("properties", {})
            self.assertIn("priority", props, f"Champ priority manquant dans {rel_path}")
            self.assertIs(
                props["priority"].get("hidden"),
                True,
                f"priority.hidden != True dans le schéma JSON de {rel_path} : {props['priority']}",
            )

        for rel_path in self.JSON_SCHEMA_EXTRA_PRIORITY_FILES:
            valves_node = self._find_valves_node(REPO_ROOT / rel_path)
            assert valves_node is not None
            priority_assign = next(
                (
                    stmt
                    for stmt in valves_node.body
                    if isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                    and stmt.target.id == "priority"
                ),
                None,
            )
            self.assertIsNotNone(priority_assign, f"Annotation priority introuvable dans {rel_path}")
            assert isinstance(priority_assign, ast.AnnAssign)
            self.assertIsInstance(priority_assign.value, ast.Call)
            kw_names = {kw.arg for kw in priority_assign.value.keywords if kw.arg is not None}
            self.assertIn("json_schema_extra", kw_names, f"json_schema_extra attendu sur {rel_path}")
            self.assertNotIn("hidden", kw_names, f"hidden=True hors json_schema_extra interdit sur {rel_path}")

    def test_has_visible_valves_policy_across_all_11_functions(self) -> None:
        expected_visible = {
            "10-owui-pipes/echo_orchestrator.py": {"DEBUG_MODE"},
            "11-owui-filters/new_context_filter.py": {
                "ENABLE_SMART_CONTEXT",
                "SMART_CONTEXT_CHUNK_LIMIT",
                "ENABLE_OFFICE_CONVERSION",
                "MAX_OFFICE_FILE_SIZE_MB",
            },
        }

        for rel_path in self.ECHO_FUNCTION_PATHS:
            valves_cls = self._extract_valves_class(rel_path)
            instance = types.SimpleNamespace(Valves=valves_cls) if valves_cls is not None else types.SimpleNamespace()
            has_visible = self.has_visible_valves(instance)
            if rel_path in expected_visible:
                self.assertTrue(has_visible, f"_has_visible_valves devrait retourner True pour {rel_path}")
                assert valves_cls is not None
                props = valves_cls.model_json_schema().get("properties", {})
                visible_keys = {
                    key
                    for key, prop in props.items()
                    if not (isinstance(prop, dict) and prop.get("hidden") is True)
                }
                self.assertEqual(visible_keys, expected_visible[rel_path], f"Champs visibles inattendus pour {rel_path}")
            else:
                self.assertFalse(has_visible, f"_has_visible_valves devrait retourner False pour {rel_path}")
                if valves_cls is not None:
                    props = valves_cls.model_json_schema().get("properties", {})
                    visible_keys = {
                        key
                        for key, prop in props.items()
                        if not (isinstance(prop, dict) and prop.get("hidden") is True)
                    }
                    self.assertEqual(visible_keys, set(), f"Des champs visibles subsistent dans {rel_path}: {visible_keys}")


if __name__ == "__main__":
    unittest.main()
