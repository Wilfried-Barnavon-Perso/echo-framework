# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Tool Specs & Binding
author: Wilfried BARNAVON
version: 7.0.0.1
description: Extraction OpenAPI/JSON Schema Pydantic v2 pur, binding closures @echo_tool, gestion Valves et chargement disque hot-reload (SD2.1).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-05 (SD2.1) — Création Clean Room Apache-2.0 : extraction specs Pydantic v2 pur sans langchain_core, bind_tool_callable, load_tools_for_turn/get_tools, validate_valves, resolve_valves_schema_options et chargement disque st_mtime_ns.

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
from functools import update_wrapper, wraps
import importlib.util
import inspect
import os
from pathlib import Path
import re
import sys
import threading
from types import ModuleType
from typing import Any, Awaitable, Callable, Optional, get_args, get_type_hints

from pydantic import BaseModel, Field, ValidationError, create_model
from pydantic.fields import FieldInfo

try:
    from fastapi import HTTPException
except ImportError:  # pragma: no cover - mode headless sans FastAPI
    HTTPException = None  # type: ignore[assignment,misc]

from echo_host_store import (
    HostAccessGrants,
    HostRecord,
    HostTools,
    decrypt_valves,
    encrypt_valves,
)

# ---------------------------------------------------------------------------
# Constantes nommées SSOT (zéro valeur magique)
# ---------------------------------------------------------------------------

# Paramètres & attributs Python / @echo_tool
TOOL_MAGIC_PARAM_PREFIX = "__"
TOOL_PRIVATE_ATTR_PREFIX = "_"
TOOL_SELF_PARAM_NAME = "self"
TOOL_EXTRA_PARAM_NAMES = frozenset(
    {
        "__id__",
        "__user__",
        "__metadata__",
        "__event_emitter__",
        "__event_call__",
        "__request__",
        "__chat_id__",
        "__messages__",
        "__files__",
        "__model__",
        "__tools__",
        "__task__",
        "__task_body__",
        "__event_name__",
        "__oauth_token__",
    }
)
TOOL_EXTRA_ID_KEY = "__id__"
TOOL_EXTRA_USER_KEY = "__user__"
TOOL_USER_VALVES_KEY = "valves"
TOOL_ECHO_META_ATTRS = (
    "__echo_on_demand__",
    "__echo_pack_id__",
    "__echo_response_schema__",
)
TOOL_ATTR_FUNCTION = "__function__"
TOOL_ATTR_EXTRA_PARAMS = "__extra_params__"
TOOL_ATTR_TOOL_ID = "__tool_id__"
TOOL_ATTR_KEYWORDS = "keywords"
TOOL_ATTR_ACTIVE_CHECKER = "_is_active_checker"
TOOL_ATTR_SIGNATURE = "__signature__"
TOOL_ATTR_WRAPPED = "__wrapped__"

# Classes & attributs d'instance outil
TOOL_RUNTIME_MODULE_PREFIX = "echo_runtime_tool_"
TOOL_CLASS_NAME = "Tools"
TOOL_VALVES_CLASS_NAME = "Valves"
TOOL_USER_VALVES_CLASS_NAME = "UserValves"
TOOL_VALVES_ATTR_NAME = "valves"
TOOL_FILE_HANDLER_ATTR = "file_handler"
TOOL_CITATION_ATTR = "citation"
TOOL_FILE_EXT = ".py"
TOOL_SERVER_PREFIX = "server:"

# Clés & valeurs JSON Schema / OpenAPI
TOOL_SCHEMA_DEFAULT_TYPE = "string"
TOOL_SCHEMA_NULL_TYPE = "null"
TOOL_SCHEMA_STR_ALIAS = "str"
TOOL_SCHEMA_OBJECT_TYPE = "object"
TOOL_SCHEMA_DEFS_KEY = "$defs"
TOOL_SCHEMA_REF_KEY = "$ref"
TOOL_SCHEMA_REF_PREFIX = "#/$defs/"
TOOL_SCHEMA_TITLE_KEY = "title"
TOOL_SCHEMA_ANYOF_KEY = "anyOf"
TOOL_SCHEMA_DEFAULT_KEY = "default"
TOOL_SCHEMA_TYPE_KEY = "type"
TOOL_SCHEMA_PROPERTIES_KEY = "properties"
TOOL_SCHEMA_ITEMS_KEY = "items"
TOOL_SCHEMA_REQUIRED_KEY = "required"
TOOL_SCHEMA_DESCRIPTION_KEY = "description"
TOOL_SCHEMA_PARAMETERS_KEY = "parameters"
TOOL_SCHEMA_NAME_KEY = "name"
TOOL_SCHEMA_MAX_REF_DEPTH = 32

# Environnement, ACL, Valves & codes HTTP
TOOL_ENV_ENABLE_TOOLS = "ENABLE_TOOLS"
TOOL_ENV_BYPASS_ADMIN_ACCESS = "BYPASS_ADMIN_ACCESS_CONTROL"
TOOL_ENV_PLUGIN_ROOT = "ECHO_PLUGIN_ROOT"
TOOL_ENV_TOOLS_DIR = "ECHO_TOOLS_DIR"
TOOL_DEFAULT_ENABLE_TOOLS = "true"
TOOL_DEFAULT_BYPASS_ADMIN_ACCESS = "false"
TOOL_DEFAULT_PLUGIN_ROOT = "/opt/ECHO"
TOOL_DEFAULT_SUBDIR = "owui-tools"
TOOL_DEV_FALLBACK_SUBDIR = "12-owui-tools"
TOOL_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
TOOL_ADMIN_ROLE = "admin"
TOOL_RESOURCE_TYPE = "tool"
TOOL_READ_PERMISSION = "read"
TOOL_HTTP_FORBIDDEN_STATUS = 403
TOOL_HTTP_BAD_REQUEST_STATUS = 400
TOOL_DISABLED_DETAIL = "Tool is disabled or no longer available"
TOOL_VALVES_INCOMPATIBLE_PREFIX = "Current Valves are incompatible with this code: "
TOOL_VALVES_MISSING_ERROR_TYPE = "missing"
TOOL_VALVES_JSON_EXTRA_INPUT_KEY = "input"
TOOL_VALVES_JSON_EXTRA_OPTIONS_KEY = "options"
TOOL_VALVES_USER_PARAM_CANDIDATES = ("__user__", "user")
TOOL_ERROR_TYPE_KEY = "type"

# Regex compilées & délimiteurs frontmatter
TOOL_REST_PARAM_RE = re.compile(r":param\s+(\w+):\s*(.*)")
TOOL_REST_STOP_RE = re.compile(r":(?:param|return)")
TOOL_REST_SPLIT_RE = re.compile(r":(?:param|return)")
TOOL_FRONTMATTER_RE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*:\s*(.*)\s*$")
TOOL_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
TOOL_FRONTMATTER_FENCE = '"""'
TOOL_COMMENT_PREFIX = "#"
TOOL_REST_DIRECTIVE_PREFIX = ":"
TOOL_UTF8_ENCODING = "utf-8"
TOOL_UTF8_BOM = "\ufeff"

_TOOL_MODULE_CACHE: dict[tuple[str, str], "CachedToolModule"] = {}
_TOOL_MODULE_CACHE_LOCK = threading.RLock()
_BUILTIN_TOOL_SPEC_CACHE: dict[Callable[..., Any], dict[str, Any]] = {}
_BUILTIN_TOOL_SPEC_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# Utilitaires internes
# ---------------------------------------------------------------------------


def _is_env_truthy(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in TOOL_TRUTHY_VALUES


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _raise_bad_request(detail: str) -> None:
    if HTTPException is not None:
        raise HTTPException(status_code=TOOL_HTTP_BAD_REQUEST_STATUS, detail=detail)
    raise ValueError(detail)


def _raise_forbidden(detail: str) -> None:
    if HTTPException is not None:
        raise HTTPException(status_code=TOOL_HTTP_FORBIDDEN_STATUS, detail=detail)
    raise PermissionError(detail)


def _copy_echo_meta_attrs(source: Any, target: Any) -> None:
    for attr_name in TOOL_ECHO_META_ATTRS:
        if hasattr(source, attr_name):
            setattr(target, attr_name, getattr(source, attr_name))


def _record_to_dict(obj: Any) -> Optional[dict[str, Any]]:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return dict(obj)
    if isinstance(obj, HostRecord):
        return obj.model_dump()
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        dumped = obj.model_dump()
        if isinstance(dumped, dict):
            return dict(dumped)
    if hasattr(obj, "__dict__"):
        return dict(vars(obj))
    return None


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _safe_get_type_hints(func: Callable[..., Any]) -> dict[str, Any]:
    """Résout les annotations de type sans jamais planter sur annotations différées."""
    candidates = [func]
    wrapped = getattr(func, TOOL_ATTR_WRAPPED, None)
    if wrapped is not None and wrapped is not func:
        candidates.append(wrapped)

    for target in candidates:
        try:
            hints = get_type_hints(target)
        except Exception:
            continue
        if isinstance(hints, dict):
            return hints
    return {}


# ---------------------------------------------------------------------------
# Couche 1 : Valves SSOT (F-D2-03)
# ---------------------------------------------------------------------------


def validate_valves(module: Any, valves: Any) -> dict[str, Any]:
    """Déchiffre, filtre et valide un payload Valves contre module.Valves."""
    decrypted = decrypt_valves(valves)
    if not isinstance(decrypted, dict):
        decrypted = {}

    filtered = {key: value for key, value in decrypted.items() if value is not None}

    if hasattr(module, TOOL_VALVES_CLASS_NAME):
        valves_cls = getattr(module, TOOL_VALVES_CLASS_NAME)
        if inspect.isclass(valves_cls):
            try:
                valves_cls(**filtered)
            except ValidationError as exc:
                errors = exc.errors()
                if errors and all(
                    err.get(TOOL_ERROR_TYPE_KEY) == TOOL_VALVES_MISSING_ERROR_TYPE
                    for err in errors
                ):
                    return filtered
                _raise_bad_request(f"{TOOL_VALVES_INCOMPATIBLE_PREFIX}{exc}")
    return filtered


def _invoke_valves_options_method(
    valves_class: type,
    method_name: str,
    user: Any,
) -> Any:
    method = getattr(valves_class, method_name, None)
    if not callable(method):
        return None

    sig = inspect.signature(method)
    params = sig.parameters
    target_callable = method

    # Si méthode d'instance non-statique/non-classmethod, tenter l'instanciation.
    if TOOL_SELF_PARAM_NAME in params:
        raw_attr = inspect.getattr_static(valves_class, method_name, None)
        if not isinstance(raw_attr, (staticmethod, classmethod)):
            target_callable = getattr(valves_class(), method_name)
            sig = inspect.signature(target_callable)
            params = sig.parameters

    call_kwargs: dict[str, Any] = {}
    for candidate in TOOL_VALVES_USER_PARAM_CANDIDATES:
        if candidate in params:
            call_kwargs[candidate] = user
            break

    return target_callable(**call_kwargs)


def resolve_valves_schema_options(
    valves_class: type,
    schema: dict[str, Any],
    user: Any = None,
) -> dict[str, Any]:
    """Résout les options dynamiques déclarées dans json_schema_extra.input.options."""
    resolved = copy.deepcopy(schema)
    model_fields = getattr(valves_class, "model_fields", None)
    if not isinstance(model_fields, dict):
        return resolved

    properties = resolved.get(TOOL_SCHEMA_PROPERTIES_KEY)
    if not isinstance(properties, dict):
        return resolved

    for field_name, field_info in model_fields.items():
        extra = getattr(field_info, "json_schema_extra", None)
        if not isinstance(extra, dict):
            continue
        input_cfg = extra.get(TOOL_VALVES_JSON_EXTRA_INPUT_KEY)
        if not isinstance(input_cfg, dict):
            continue
        options_ref = input_cfg.get(TOOL_VALVES_JSON_EXTRA_OPTIONS_KEY)
        if not isinstance(options_ref, str) or not options_ref:
            continue
        if not callable(getattr(valves_class, options_ref, None)):
            continue

        dynamic_options = _invoke_valves_options_method(valves_class, options_ref, user)
        if dynamic_options is None:
            continue

        prop_schema = properties.get(field_name)
        if not isinstance(prop_schema, dict):
            continue
        prop_input = prop_schema.setdefault(TOOL_VALVES_JSON_EXTRA_INPUT_KEY, {})
        if isinstance(prop_input, dict):
            prop_input[TOOL_VALVES_JSON_EXTRA_OPTIONS_KEY] = list(dynamic_options)

    return resolved


# ---------------------------------------------------------------------------
# Couche 2 : Chargement disque hot-reload st_mtime_ns (F-D2-04)
# ---------------------------------------------------------------------------


@dataclass
class CachedToolModule:
    """Entrée de cache disque indexée par chemin résolu et st_mtime_ns."""

    mtime_ns: int
    file_path: Path
    content: str
    instance: Any
    frontmatter: dict[str, str]
    module: ModuleType


def parse_tool_frontmatter(
    content: str,
    *,
    lowercase_keys: bool = True,
) -> dict[str, str]:
    """Extrait les métadonnées clé:valeur du docstring d'en-tête d'un outil Python."""
    if not content:
        return {}

    text = content.lstrip(TOOL_UTF8_BOM + " \t\r\n")
    if not text.startswith(TOOL_FRONTMATTER_FENCE):
        return {}

    closing_idx = text.find(TOOL_FRONTMATTER_FENCE, len(TOOL_FRONTMATTER_FENCE))
    if closing_idx == -1:
        return {}

    block = text[len(TOOL_FRONTMATTER_FENCE):closing_idx]
    frontmatter: dict[str, str] = {}
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(TOOL_COMMENT_PREFIX):
            continue
        match = TOOL_FRONTMATTER_RE.match(stripped)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if lowercase_keys:
            key = key.lower()
        frontmatter[key] = value
    return frontmatter


def resolve_tool_path(
    tool_id: str,
    tools_dir: Optional[Path | str] = None,
) -> Optional[Path]:
    """Résout le chemin sécurisé d'un fichier outil (anti path traversal)."""
    if not isinstance(tool_id, str) or not TOOL_SAFE_ID_RE.match(tool_id):
        return None

    filename = f"{tool_id}{TOOL_FILE_EXT}"
    candidates: list[Path] = []
    if tools_dir is not None:
        candidates.append(Path(tools_dir))
    else:
        env_tools_dir = os.environ.get(TOOL_ENV_TOOLS_DIR)
        if env_tools_dir:
            candidates.append(Path(env_tools_dir))
        plugin_root = Path(os.environ.get(TOOL_ENV_PLUGIN_ROOT, TOOL_DEFAULT_PLUGIN_ROOT))
        candidates.append(plugin_root / TOOL_DEFAULT_SUBDIR)
        repo_fallback = Path(__file__).resolve().parent.parent / TOOL_DEV_FALLBACK_SUBDIR
        candidates.append(repo_fallback)

    for base_dir in candidates:
        try:
            resolved_base = base_dir.resolve()
            candidate = (resolved_base / filename).resolve()
        except OSError:
            continue
        if candidate.parent != resolved_base:
            continue
        if candidate.is_file():
            return candidate
    return None


def clear_tool_module_cache() -> None:
    """Vide le cache mémoire des modules outils chargés depuis le disque."""
    with _TOOL_MODULE_CACHE_LOCK:
        _TOOL_MODULE_CACHE.clear()


def load_tool_module_from_disk(
    tool_id: str,
    *,
    tools_dir: Optional[Path | str] = None,
    force_reload: bool = False,
) -> Optional[tuple[Any, dict[str, str], ModuleType, str, bool]]:
    """Charge un module outil depuis le disque avec hot-reload sur st_mtime_ns."""
    file_path = resolve_tool_path(tool_id, tools_dir=tools_dir)
    if file_path is None:
        return None

    cache_key = (str(file_path), tool_id)
    mtime_ns = file_path.stat().st_mtime_ns

    with _TOOL_MODULE_CACHE_LOCK:
        cached = _TOOL_MODULE_CACHE.get(cache_key)
        if not force_reload and cached is not None and cached.mtime_ns == mtime_ns:
            return (
                cached.instance,
                dict(cached.frontmatter),
                cached.module,
                cached.content,
                False,
            )

        content = file_path.read_text(encoding=TOOL_UTF8_ENCODING)
        frontmatter = parse_tool_frontmatter(content)

        module_name = f"{TOOL_RUNTIME_MODULE_PREFIX}{tool_id}"
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to create module spec for tool '{tool_id}'")

        module = importlib.util.module_from_spec(spec)
        # Enregistrer le module avant exec_module pour que @echo_tool résolve ECHO_TOOL_PACK.
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise

        tools_cls = getattr(module, TOOL_CLASS_NAME, None)
        instance = tools_cls() if inspect.isclass(tools_cls) else None

        _TOOL_MODULE_CACHE[cache_key] = CachedToolModule(
            mtime_ns=mtime_ns,
            file_path=file_path,
            content=content,
            instance=instance,
            frontmatter=frontmatter,
            module=module,
        )
        return (instance, dict(frontmatter), module, content, True)


# ---------------------------------------------------------------------------
# Couche 3 : Introspection & extraction OpenAPI Pydantic v2 pur (F-D2-01)
# ---------------------------------------------------------------------------


def parse_description(docstring: Optional[str]) -> str:
    """Extrait la description précédant la première directive :param ou :return."""
    if not docstring:
        return ""
    lines = [line.strip() for line in docstring.strip().split("\n")]
    description_lines: list[str] = []
    for line in lines:
        if TOOL_REST_STOP_RE.match(line):
            break
        description_lines.append(line)
    return "\n".join(description_lines)


def parse_docstring(docstring: Optional[str]) -> dict[str, str]:
    """Extrait les descriptions :param reST multi-lignes en excluant les clés __*."""
    if not docstring:
        return {}

    param_descriptions: dict[str, str] = {}
    current_param: Optional[str] = None

    for raw_line in docstring.splitlines():
        line = raw_line.strip()
        param_match = TOOL_REST_PARAM_RE.match(line)
        if param_match:
            param_name, param_description = param_match.groups()
            current_param = (
                None if param_name.startswith(TOOL_MAGIC_PARAM_PREFIX) else param_name
            )
            if current_param:
                param_descriptions[current_param] = param_description
            continue

        if line.startswith(TOOL_REST_DIRECTIVE_PREFIX):
            current_param = None
            continue

        if current_param and line:
            param_descriptions[current_param] = "\n".join(
                filter(None, [param_descriptions[current_param], line])
            )

    return param_descriptions


def get_functions_from_tool(tool: object) -> list[Callable[..., Any]]:
    """Retourne les méthodes publiques appelables d'une instance Tools (hors classes)."""
    functions: list[Callable[..., Any]] = []
    for name in dir(tool):
        if name.startswith(TOOL_PRIVATE_ATTR_PREFIX):
            continue
        attr = getattr(tool, name)
        if callable(attr) and not inspect.isclass(attr):
            functions.append(attr)
    return functions


def convert_function_to_pydantic_model(
    func: Callable[..., Any],
    function_introspection: Optional[tuple[inspect.Signature, dict[str, Any]]] = None,
) -> type[BaseModel]:
    """Construit un modèle Pydantic v2 pur depuis la signature et le docstring d'une fonction."""
    if function_introspection is not None:
        sig, type_hints = function_introspection
    else:
        sig = inspect.signature(func)
        type_hints = _safe_get_type_hints(func)

    param_descriptions = parse_docstring(func.__doc__)
    field_defs: dict[str, Any] = {}

    for name, param in sig.parameters.items():
        if name == TOOL_SELF_PARAM_NAME or name.startswith(TOOL_MAGIC_PARAM_PREFIX):
            continue

        if name in type_hints:
            type_hint = type_hints[name]
        elif (
            param.annotation is not inspect.Parameter.empty
            and not isinstance(param.annotation, str)
        ):
            type_hint = param.annotation
        else:
            type_hint = Any

        default_value = (
            param.default if param.default is not inspect.Parameter.empty else ...
        )
        param_description = param_descriptions.get(name)

        if isinstance(default_value, FieldInfo):
            # Évite le TypeError V6 Field(FieldInfo, description=...) et met à jour _attributes_set.
            if param_description and not default_value.description:
                field_info = FieldInfo.merge_field_infos(
                    default_value, Field(description=param_description)
                )
            else:
                field_info = copy.copy(default_value)
            field_defs[name] = (type_hint, field_info)
        elif param_description:
            field_defs[name] = (
                type_hint,
                Field(default_value, description=param_description),
            )
        else:
            field_defs[name] = (type_hint, default_value)

    model = create_model(func.__name__, **field_defs)
    model.__doc__ = parse_description(func.__doc__)
    return model


def _dereference_json_schema(
    node: Any,
    defs: dict[str, Any],
    *,
    _depth: int = 0,
    _seen: frozenset[str] = frozenset(),
) -> Any:
    """Résout récursivement les références #/$defs/... avec garde anti-cycle."""
    if isinstance(node, list):
        return [
            _dereference_json_schema(item, defs, _depth=_depth + 1, _seen=_seen)
            for item in node
        ]
    if not isinstance(node, dict):
        return node

    if TOOL_SCHEMA_REF_KEY in node:
        ref = node[TOOL_SCHEMA_REF_KEY]
        if (
            isinstance(ref, str)
            and ref.startswith(TOOL_SCHEMA_REF_PREFIX)
            and _depth < TOOL_SCHEMA_MAX_REF_DEPTH
        ):
            def_name = ref[len(TOOL_SCHEMA_REF_PREFIX):]
            if def_name in defs and def_name not in _seen:
                target = _dereference_json_schema(
                    copy.deepcopy(defs[def_name]),
                    defs,
                    _depth=_depth + 1,
                    _seen=_seen | {def_name},
                )
                if isinstance(target, dict):
                    merged = copy.deepcopy(target)
                    for key, value in node.items():
                        if key == TOOL_SCHEMA_REF_KEY:
                            continue
                        if key not in merged:
                            merged[key] = _dereference_json_schema(
                                value,
                                defs,
                                _depth=_depth + 1,
                                _seen=_seen,
                            )
                    return merged

    return {
        key: _dereference_json_schema(value, defs, _depth=_depth + 1, _seen=_seen)
        for key, value in node.items()
        if key != TOOL_SCHEMA_REF_KEY
    }


def convert_pydantic_model_to_openai_function_spec(
    model: type[BaseModel],
) -> dict[str, Any]:
    """Convertit un modèle Pydantic v2 en spécification de fonction OpenAI canonique."""
    raw_schema = model.model_json_schema()
    defs = raw_schema.pop(TOOL_SCHEMA_DEFS_KEY, {})
    resolved = _dereference_json_schema(raw_schema, defs if isinstance(defs, dict) else {})

    description = (model.__doc__ or "").strip() or str(
        resolved.get(TOOL_SCHEMA_DESCRIPTION_KEY) or ""
    ).strip()

    parameters: dict[str, Any] = {
        TOOL_SCHEMA_TYPE_KEY: resolved.get(TOOL_SCHEMA_TYPE_KEY, TOOL_SCHEMA_OBJECT_TYPE),
        TOOL_SCHEMA_PROPERTIES_KEY: resolved.get(TOOL_SCHEMA_PROPERTIES_KEY, {}),
    }
    required = resolved.get(TOOL_SCHEMA_REQUIRED_KEY)
    if required:
        parameters[TOOL_SCHEMA_REQUIRED_KEY] = list(required)

    return {
        TOOL_SCHEMA_NAME_KEY: model.__name__,
        TOOL_SCHEMA_DESCRIPTION_KEY: description,
        TOOL_SCHEMA_PARAMETERS_KEY: parameters,
    }


def clean_properties(schema: dict[str, Any]) -> None:
    """Nettoie un nœud JSON Schema sans jamais supprimer une propriété métier nommée 'title'."""
    if not isinstance(schema, dict):
        return

    schema.pop(TOOL_SCHEMA_TITLE_KEY, None)

    if TOOL_SCHEMA_ANYOF_KEY in schema and isinstance(
        schema[TOOL_SCHEMA_ANYOF_KEY], list
    ):
        non_null = [
            branch
            for branch in schema[TOOL_SCHEMA_ANYOF_KEY]
            if not (
                isinstance(branch, dict)
                and branch.get(TOOL_SCHEMA_TYPE_KEY) == TOOL_SCHEMA_NULL_TYPE
            )
        ]
        if len(non_null) == 1 and isinstance(non_null[0], dict):
            branch = copy.deepcopy(non_null[0])
            has_parent_desc = TOOL_SCHEMA_DESCRIPTION_KEY in schema
            parent_desc = schema.get(TOOL_SCHEMA_DESCRIPTION_KEY)
            schema.pop(TOOL_SCHEMA_ANYOF_KEY, None)
            schema.update(branch)
            if has_parent_desc and TOOL_SCHEMA_DESCRIPTION_KEY not in branch:
                schema[TOOL_SCHEMA_DESCRIPTION_KEY] = parent_desc
            schema.pop(TOOL_SCHEMA_TITLE_KEY, None)
        else:
            schema[TOOL_SCHEMA_ANYOF_KEY] = non_null
            for branch in non_null:
                if isinstance(branch, dict):
                    clean_properties(branch)

    if TOOL_SCHEMA_DEFAULT_KEY in schema and schema[TOOL_SCHEMA_DEFAULT_KEY] is None:
        del schema[TOOL_SCHEMA_DEFAULT_KEY]

    if schema.get(TOOL_SCHEMA_TYPE_KEY) == TOOL_SCHEMA_STR_ALIAS:
        schema[TOOL_SCHEMA_TYPE_KEY] = TOOL_SCHEMA_DEFAULT_TYPE

    if (
        TOOL_SCHEMA_TYPE_KEY not in schema
        and TOOL_SCHEMA_ANYOF_KEY not in schema
        and TOOL_SCHEMA_PROPERTIES_KEY not in schema
    ):
        schema[TOOL_SCHEMA_TYPE_KEY] = TOOL_SCHEMA_DEFAULT_TYPE

    properties = schema.get(TOOL_SCHEMA_PROPERTIES_KEY)
    if isinstance(properties, dict):
        for prop_schema in properties.values():
            if isinstance(prop_schema, dict):
                clean_properties(prop_schema)

    items = schema.get(TOOL_SCHEMA_ITEMS_KEY)
    if isinstance(items, dict):
        clean_properties(items)


def clean_openai_tool_schema(spec: dict[str, Any]) -> dict[str, Any]:
    """Retourne une copie nettoyée d'une spécification outil OpenAI."""
    cleaned_spec = copy.deepcopy(spec)
    parameters = cleaned_spec.get(TOOL_SCHEMA_PARAMETERS_KEY)
    if isinstance(parameters, dict):
        clean_properties(parameters)
    return cleaned_spec


def get_tool_specs(tool_instance: object) -> list[dict[str, Any]]:
    """Extrait l'ensemble des spécifications OpenAI nettoyées d'une instance Tools."""
    specs: list[dict[str, Any]] = []
    for func in get_functions_from_tool(tool_instance):
        model = convert_function_to_pydantic_model(func)
        raw_spec = convert_pydantic_model_to_openai_function_spec(model)
        specs.append(clean_openai_tool_schema(raw_spec))
    return specs


def get_builtin_tool_spec(func: Callable[..., Any]) -> dict[str, Any]:
    """Construit et met en cache la spécification OpenAI d'une fonction outil unitaire."""
    with _BUILTIN_TOOL_SPEC_LOCK:
        cached = _BUILTIN_TOOL_SPEC_CACHE.get(func)
        if cached is not None:
            return copy.deepcopy(cached)

    model = convert_function_to_pydantic_model(func)
    spec = clean_openai_tool_schema(convert_pydantic_model_to_openai_function_spec(model))

    with _BUILTIN_TOOL_SPEC_LOCK:
        _BUILTIN_TOOL_SPEC_CACHE[func] = copy.deepcopy(spec)
    return spec


# ---------------------------------------------------------------------------
# Couche 4 : Binding closures, coercition, garde & chargement tour (F-D2-02)
# ---------------------------------------------------------------------------


def coerce_tool_kwargs(
    kwargs: dict[str, Any],
    sig: inspect.Signature,
    type_hints: dict[str, Any],
) -> dict[str, Any]:
    """Coerce les types scalaires courants (str<->int/float hors bool) sans muter l'entrée."""
    coerced = dict(kwargs)
    none_type = type(None)

    for name, value in list(coerced.items()):
        param = sig.parameters.get(name)
        if param is None:
            continue
        annotation = type_hints.get(name, param.annotation)
        union_args = set(get_args(annotation))

        if isinstance(value, str) and (
            annotation is int or union_args == {int, none_type}
        ):
            try:
                coerced[name] = int(value)
            except ValueError:
                pass
        elif (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and (annotation is str or union_args == {str, none_type})
        ):
            coerced[name] = str(value)

    return coerced


def bind_tool_callable(
    func: Callable[..., Any],
    extra_params: dict[str, Any],
    *,
    function_introspection: Optional[tuple[inspect.Signature, dict[str, Any]]] = None,
) -> Callable[..., Awaitable[Any]]:
    """Lie sélectivement extra_params aux seuls paramètres présents dans la signature."""
    if function_introspection is not None:
        sig, type_hints = function_introspection
    else:
        sig = inspect.signature(func)
        type_hints = _safe_get_type_hints(func)

    bound_extra = {key: value for key, value in extra_params.items() if key in sig.parameters}
    new_params = [param for name, param in sig.parameters.items() if name not in bound_extra]
    new_sig = sig.replace(parameters=new_params)

    if inspect.iscoroutinefunction(func):

        async def bound(*args: Any, **kwargs: Any) -> Any:
            coerced = coerce_tool_kwargs(kwargs, sig, type_hints)
            return await func(*args, **{**bound_extra, **coerced})

    else:

        async def bound(*args: Any, **kwargs: Any) -> Any:
            coerced = coerce_tool_kwargs(kwargs, sig, type_hints)
            return await asyncio.to_thread(func, *args, **{**bound_extra, **coerced})

    update_wrapper(bound, func)
    setattr(bound, TOOL_ATTR_SIGNATURE, new_sig)
    setattr(bound, TOOL_ATTR_FUNCTION, func)
    setattr(bound, TOOL_ATTR_EXTRA_PARAMS, bound_extra)
    setattr(bound, TOOL_ATTR_KEYWORDS, bound_extra)
    _copy_echo_meta_attrs(func, bound)
    return bound


async def get_async_tool_function_and_apply_extra_params(
    function: Callable[..., Any],
    extra_params: dict[str, Any],
    function_introspection: Optional[tuple[inspect.Signature, dict[str, Any]]] = None,
) -> Callable[..., Awaitable[Any]]:
    """Alias asynchrone compatible V6 de bind_tool_callable."""
    return bind_tool_callable(
        function,
        extra_params,
        function_introspection=function_introspection,
    )


def guard_tool_enabled(
    tool_id: str,
    function: Callable[..., Awaitable[Any]],
    *,
    is_active_checker: Optional[Callable[[str], Awaitable[bool]]] = None,
) -> Callable[..., Awaitable[Any]]:
    """Enveloppe un callable outil d'une vérification dynamique d'activation."""
    checker = is_active_checker or HostTools.is_tool_active

    @wraps(function)
    async def guarded(*args: Any, **kwargs: Any) -> Any:
        is_active = await _maybe_await(checker(tool_id))
        if not is_active:
            _raise_forbidden(TOOL_DISABLED_DETAIL)
        return await function(*args, **kwargs)

    setattr(guarded, TOOL_ATTR_TOOL_ID, tool_id)
    setattr(guarded, TOOL_ATTR_ACTIVE_CHECKER, checker)
    for attr_name in (
        TOOL_ATTR_KEYWORDS,
        TOOL_ATTR_FUNCTION,
        TOOL_ATTR_EXTRA_PARAMS,
        TOOL_ATTR_SIGNATURE,
    ):
        if hasattr(function, attr_name):
            setattr(guarded, attr_name, getattr(function, attr_name))
    _copy_echo_meta_attrs(function, guarded)
    return guarded


def rebind_tool_callable(
    function: Callable[..., Any],
    extra_params: dict[str, Any],
) -> Callable[..., Awaitable[Any]]:
    """Re-lie un callable déjà lié en fusionnant anciens extra_params/keywords et nouveaux."""
    raw_func = getattr(function, TOOL_ATTR_FUNCTION, function)
    merged_extra: dict[str, Any] = {}

    prev_extra = getattr(function, TOOL_ATTR_EXTRA_PARAMS, None)
    if isinstance(prev_extra, dict):
        merged_extra.update(prev_extra)

    prev_keywords = getattr(function, TOOL_ATTR_KEYWORDS, None)
    if isinstance(prev_keywords, dict):
        merged_extra.update(prev_keywords)

    merged_extra.update(extra_params)
    rebound = bind_tool_callable(raw_func, merged_extra)

    tool_id = getattr(function, TOOL_ATTR_TOOL_ID, None)
    if tool_id:
        checker = getattr(function, TOOL_ATTR_ACTIVE_CHECKER, None)
        rebound = guard_tool_enabled(tool_id, rebound, is_active_checker=checker)
    return rebound


async def get_updated_tool_function(
    function: Callable[..., Any],
    extra_params: dict[str, Any],
) -> Callable[..., Awaitable[Any]]:
    """Alias asynchrone compatible V6 de rebind_tool_callable."""
    return rebind_tool_callable(function, extra_params)


def _sanitize_runtime_spec(spec: dict[str, Any], raw_func: Callable[..., Any], fn_name: str) -> dict[str, Any]:
    spec_copy = copy.deepcopy(spec)
    parameters = spec_copy.get(TOOL_SCHEMA_PARAMETERS_KEY)
    if isinstance(parameters, dict):
        properties = parameters.get(TOOL_SCHEMA_PROPERTIES_KEY)
        if isinstance(properties, dict):
            cleaned_props: dict[str, Any] = {}
            for prop_name, prop_schema in properties.items():
                if prop_name.startswith(TOOL_MAGIC_PARAM_PREFIX):
                    continue
                if isinstance(prop_schema, dict):
                    prop_copy = copy.deepcopy(prop_schema)
                    clean_properties(prop_copy)
                    cleaned_props[prop_name] = prop_copy
                else:
                    cleaned_props[prop_name] = prop_schema
            parameters[TOOL_SCHEMA_PROPERTIES_KEY] = cleaned_props

        required = parameters.get(TOOL_SCHEMA_REQUIRED_KEY)
        if isinstance(required, list):
            filtered_required = [
                req_name
                for req_name in required
                if not (isinstance(req_name, str) and req_name.startswith(TOOL_MAGIC_PARAM_PREFIX))
            ]
            if filtered_required:
                parameters[TOOL_SCHEMA_REQUIRED_KEY] = filtered_required
            else:
                parameters.pop(TOOL_SCHEMA_REQUIRED_KEY, None)

    doc = getattr(raw_func, "__doc__", None)
    short_desc = (
        TOOL_REST_SPLIT_RE.split(doc, maxsplit=1)[0].strip()
        if isinstance(doc, str) and doc.strip()
        else ""
    )
    spec_copy[TOOL_SCHEMA_DESCRIPTION_KEY] = short_desc or fn_name
    return spec_copy


def _instantiate_tool_for_turn(
    tool_id: str,
    tool_record: Any,
    tool_loader: Optional[Callable[[str, Any], Any]],
    tools_dir: Optional[Path | str],
) -> Optional[Any]:
    if tool_loader is not None:
        return tool_loader(tool_id, tool_record)

    loaded = load_tool_module_from_disk(tool_id, tools_dir=tools_dir)
    if loaded is None:
        return None
    cached_instance, _frontmatter, loaded_mod, _content, _reloaded = loaded
    tools_cls = getattr(loaded_mod, TOOL_CLASS_NAME, None)
    # Instance fraîche par tour pour isoler module.valves entre requêtes concurrentes.
    if inspect.isclass(tools_cls):
        return tools_cls()
    return cached_instance


async def load_tools_for_turn(
    tool_ids: list[str],
    user: Any,
    extra_params: dict[str, Any],
    *,
    request: Any = None,
    tool_loader: Optional[Callable[[str, Any], Any]] = None,
    tools_dir: Optional[Path | str] = None,
    enable_tools: Optional[bool] = None,
    bypass_admin_access_control: Optional[bool] = None,
) -> dict[str, dict[str, Any]]:
    """Charge, contrôle les ACL, hydrate Valves/UserValves et lie les outils d'un tour."""
    tools_enabled = (
        _is_env_truthy(TOOL_ENV_ENABLE_TOOLS, TOOL_DEFAULT_ENABLE_TOOLS)
        if enable_tools is None
        else enable_tools
    )
    if not tools_enabled or not tool_ids:
        return {}

    local_tool_ids = [
        tid
        for tid in tool_ids
        if isinstance(tid, str) and tid and not tid.startswith(TOOL_SERVER_PREFIX)
    ]
    if not local_tool_ids:
        return {}

    bypass_admin = (
        _is_env_truthy(TOOL_ENV_BYPASS_ADMIN_ACCESS, TOOL_DEFAULT_BYPASS_ADMIN_ACCESS)
        if bypass_admin_access_control is None
        else bypass_admin_access_control
    )
    user_id = _extract_attr(user, "id")
    user_role = _extract_attr(user, "role")
    user_dict = _record_to_dict(user)
    extra_user_dict = _record_to_dict(extra_params.get(TOOL_EXTRA_USER_KEY))
    base_user_dict: Optional[dict[str, Any]]
    if user_dict is not None or extra_user_dict is not None:
        base_user_dict = {**(user_dict or {}), **(extra_user_dict or {})}
    else:
        base_user_dict = None

    tools_records = await _maybe_await(HostTools.get_tools_by_ids(local_tool_ids))
    if isinstance(tools_records, dict):
        tools_by_id = {
            str(tool_key): rec
            for tool_key, rec in tools_records.items()
            if rec is not None
        }
    elif isinstance(tools_records, list):
        tools_by_id = {
            str(_extract_attr(rec, "id")): rec
            for rec in tools_records
            if _extract_attr(rec, "id") is not None
        }
    else:
        return {}

    tools_dict: dict[str, dict[str, Any]] = {}
    for tool_id in local_tool_ids:
        tool_record = tools_by_id.get(tool_id)
        if tool_record is None:
            continue
        is_active = _extract_attr(tool_record, "is_active", True)
        if is_active is False:
            continue

        owner_id = _extract_attr(tool_record, "user_id")
        is_admin_allowed = user_role == TOOL_ADMIN_ROLE and bypass_admin
        is_owner = user_id is not None and owner_id == user_id
        if not (is_admin_allowed or is_owner):
            has_read = await _maybe_await(
                HostAccessGrants.has_access(
                    user_id=user_id,
                    resource_type=TOOL_RESOURCE_TYPE,
                    resource_id=tool_id,
                    permission=TOOL_READ_PERMISSION,
                )
            )
            if not has_read:
                continue

        module = await _maybe_await(
            _instantiate_tool_for_turn(tool_id, tool_record, tool_loader, tools_dir)
        )
        if module is None:
            continue

        if hasattr(module, TOOL_VALVES_ATTR_NAME) and hasattr(
            module, TOOL_VALVES_CLASS_NAME
        ):
            valves_cls = getattr(module, TOOL_VALVES_CLASS_NAME)
            valves_db = await _maybe_await(HostTools.get_tool_valves_by_id(tool_id))
            decrypted_valves = decrypt_valves(valves_db) if valves_db else {}
            if not isinstance(decrypted_valves, dict):
                decrypted_valves = {}
            setattr(module, TOOL_VALVES_ATTR_NAME, valves_cls(**decrypted_valves))

        tool_extra = dict(extra_params)
        if request is not None and "__request__" not in tool_extra:
            tool_extra["__request__"] = request
        tool_extra[TOOL_EXTRA_ID_KEY] = tool_id

        user_copy = copy.deepcopy(base_user_dict) if base_user_dict is not None else None
        if hasattr(module, TOOL_USER_VALVES_CLASS_NAME):
            user_valves_cls = getattr(module, TOOL_USER_VALVES_CLASS_NAME)
            user_valves_db = (
                await _maybe_await(
                    HostTools.get_user_valves_by_id_and_user_id(tool_id, user_id)
                )
                if user_id is not None
                else None
            )
            decrypted_user_valves = (
                decrypt_valves(user_valves_db) if user_valves_db else {}
            )
            if not isinstance(decrypted_user_valves, dict):
                decrypted_user_valves = {}
            if user_copy is None:
                user_copy = {}
            user_copy[TOOL_USER_VALVES_KEY] = user_valves_cls(**decrypted_user_valves)
        if user_copy is not None:
            tool_extra[TOOL_EXTRA_USER_KEY] = user_copy

        raw_specs = _extract_attr(tool_record, "specs")
        specs = copy.deepcopy(raw_specs) if raw_specs else get_tool_specs(module)
        if not isinstance(specs, list):
            continue

        file_handler = bool(getattr(module, TOOL_FILE_HANDLER_ATTR, False))
        citation = bool(getattr(module, TOOL_CITATION_ATTR, False))

        for spec in specs:
            if not isinstance(spec, dict):
                continue
            fn_name = spec.get(TOOL_SCHEMA_NAME_KEY)
            if not isinstance(fn_name, str) or not fn_name:
                continue
            raw_fn = getattr(module, fn_name, None)
            if not callable(raw_fn):
                continue

            bound_cb = bind_tool_callable(raw_fn, tool_extra)
            guarded_cb = guard_tool_enabled(tool_id, bound_cb)
            spec_copy = _sanitize_runtime_spec(spec, raw_fn, fn_name)

            tool_key = fn_name
            while tool_key in tools_dict:
                tool_key = f"{tool_id}_{tool_key}"

            tools_dict[tool_key] = {
                "tool_id": tool_id,
                "callable": guarded_cb,
                "spec": spec_copy,
                "metadata": {
                    TOOL_FILE_HANDLER_ATTR: file_handler,
                    TOOL_CITATION_ATTR: citation,
                },
            }

    return tools_dict


async def get_tools(
    request: Any,
    tool_ids: list[str],
    user: Any,
    extra_params: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Alias strict compatible V6 de load_tools_for_turn."""
    return await load_tools_for_turn(
        tool_ids,
        user,
        extra_params,
        request=request,
    )


__all__ = [
    # Constantes publiques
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
    # Valves SSOT
    "encrypt_valves",
    "decrypt_valves",
    "validate_valves",
    "resolve_valves_schema_options",
    # Chargement disque hot-reload
    "CachedToolModule",
    "parse_tool_frontmatter",
    "resolve_tool_path",
    "load_tool_module_from_disk",
    "clear_tool_module_cache",
    # Extraction OpenAPI Pydantic v2
    "parse_description",
    "parse_docstring",
    "get_functions_from_tool",
    "convert_function_to_pydantic_model",
    "convert_pydantic_model_to_openai_function_spec",
    "clean_properties",
    "clean_openai_tool_schema",
    "get_tool_specs",
    "get_builtin_tool_spec",
    # Binding & exécution tour
    "coerce_tool_kwargs",
    "bind_tool_callable",
    "get_async_tool_function_and_apply_extra_params",
    "rebind_tool_callable",
    "get_updated_tool_function",
    "guard_tool_enabled",
    "load_tools_for_turn",
    "get_tools",
]
