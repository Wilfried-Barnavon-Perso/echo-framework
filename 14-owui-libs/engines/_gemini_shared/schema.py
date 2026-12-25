# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Shared Schema
author: Wilfried BARNAVON
version: 6.51.3.1
description: Normalisation des schémas JSON/Pydantic et nettoyage des déclarations d'outils Gemini.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.51.3.1: Extraction autonome de GEMINI_SUPPORTED_SCHEMA_KEYS, normalize_response_schema et clean_gemini_tool_parameters.

import copy
from typing import Any, Optional, Type, Union

from pydantic import BaseModel

from echo_constants import GEMINI_ALLOWED_SCHEMA_KEYS

GEMINI_SUPPORTED_SCHEMA_KEYS: frozenset[str] = frozenset({
    "type",
    "description",
    "enum",
    "nullable",
    "properties",
    "required",
    "items",
})

GEMINI_TYPE_MAPPING: dict[str, str] = {
    "object": "OBJECT",
    "array": "ARRAY",
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
}


def normalize_response_schema(schema: Union[Type[BaseModel], dict[str, Any], None]) -> Optional[dict[str, Any]]:
    """Normalise un modèle Pydantic ou un JSON Schema brut au format Gemini OpenAPI 3.0."""
    if schema is None:
        return None

    if isinstance(schema, type) and issubclass(schema, BaseModel):
        if hasattr(schema, "model_json_schema"):
            raw_dict = schema.model_json_schema()
        else:
            raw_dict = schema.schema()
    elif isinstance(schema, dict):
        raw_dict = schema
    else:
        return None

    root = copy.deepcopy(raw_dict)
    defs = root.pop("$defs", root.pop("definitions", {}))

    def _resolve_node(node: Any) -> Any:
        if not isinstance(node, dict):
            return node

        current = dict(node)

        ref = current.pop("$ref", None)
        if ref and isinstance(ref, str):
            ref_name = ref.split("/")[-1]
            if ref_name in defs:
                resolved_def = copy.deepcopy(defs[ref_name])
                for k, v in current.items():
                    resolved_def[k] = v
                current = resolved_def

        branches = current.pop("anyOf", current.pop("oneOf", None))
        if isinstance(branches, list) and branches:
            if any(isinstance(b, dict) and b.get("type") == "null" for b in branches):
                current["nullable"] = True
            non_null = [b for b in branches if isinstance(b, dict) and b.get("type") != "null"]
            if non_null:
                primary = copy.deepcopy(non_null[0])
                for k, v in primary.items():
                    if k not in current:
                        current[k] = v

        prefix_items = current.pop("prefixItems", None)
        if prefix_items and "items" not in current:
            if isinstance(prefix_items, list) and prefix_items:
                current["items"] = prefix_items[0]
            elif isinstance(prefix_items, dict):
                current["items"] = prefix_items

        raw_type = current.get("type")
        if isinstance(raw_type, str):
            t_lower = raw_type.lower()
            if t_lower in GEMINI_TYPE_MAPPING:
                current["type"] = GEMINI_TYPE_MAPPING[t_lower]
            elif t_lower == "null":
                current["nullable"] = True
                current.pop("type", None)
        elif isinstance(raw_type, list):
            if "null" in raw_type:
                current["nullable"] = True
            non_null_types = [t for t in raw_type if t != "null"]
            if non_null_types:
                t_first = non_null_types[0].lower()
                if t_first in GEMINI_TYPE_MAPPING:
                    current["type"] = GEMINI_TYPE_MAPPING[t_first]

        if "properties" in current and isinstance(current["properties"], dict):
            current["properties"] = {k: _resolve_node(v) for k, v in current["properties"].items()}

        if "items" in current:
            current["items"] = _resolve_node(current["items"])

        return {k: v for k, v in current.items() if k in GEMINI_SUPPORTED_SCHEMA_KEYS}

    return _resolve_node(root)


def clean_gemini_tool_parameters(schema: Any) -> Any:
    """Filtre récursivement un schéma de paramètres d'outil selon GEMINI_ALLOWED_SCHEMA_KEYS sans muter l'entrée."""
    if not isinstance(schema, dict):
        return schema

    cleaned = {k: v for k, v in schema.items() if k in GEMINI_ALLOWED_SCHEMA_KEYS}
    if "properties" in cleaned and isinstance(cleaned["properties"], dict):
        cleaned["properties"] = {
            k: clean_gemini_tool_parameters(v) for k, v in cleaned["properties"].items()
        }
    if "items" in cleaned and isinstance(cleaned["items"], dict):
        cleaned["items"] = clean_gemini_tool_parameters(cleaned["items"])
    return cleaned


def clean_gemini_tools(tools: Any) -> Any:
    """Retourne une copie des déclarations d'outils Gemini avec des schémas de paramètres purgés."""
    if not isinstance(tools, list):
        return tools

    cleaned_tools: list[Any] = []
    for tool in tools:
        if not isinstance(tool, dict):
            cleaned_tools.append(tool)
            continue
        new_tool = dict(tool)
        for decl_key in ("functionDeclarations", "function_declarations"):
            decls = tool.get(decl_key)
            if isinstance(decls, list):
                new_decls: list[Any] = []
                for fn in decls:
                    if isinstance(fn, dict) and "parameters" in fn:
                        new_fn = dict(fn)
                        new_fn["parameters"] = clean_gemini_tool_parameters(fn["parameters"])
                        new_decls.append(new_fn)
                    else:
                        new_decls.append(fn)
                new_tool[decl_key] = new_decls
        cleaned_tools.append(new_tool)
    return cleaned_tools
