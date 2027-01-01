# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Audit KISS/SSOT
author: Wilfried BARNAVON
version: 7.0.0.8
description: Audit AST deterministe KISS/SSOT et gardes frontiere Apache 2.0 (Lots 1..5 + V7-08b..V7-16).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.8: Lot V7-16 — Bascule des chemins open_webui/echo -> echo_server/echo et v7_ui -> src, extension SPDX Apache-2.0 à 100 % de src/, et ajout de la passe #16 audit_zero_open_webui_references.
# 7.0.0.7: Lot V7-10 (fix(v7-contract)) — Exemption nominative _V7_LAYER_SQLITE3_TRANSPLANTED_ECHO_EXEMPT pour echo/chat_windowing.py et echo/routers/telemetry.py (bases SQLite RO non-webui.db).
# 7.0.0.6: Lot V7-09 (Option A) — Plafonds nominatifs anti-croissance _V7_LOC_TRANSPLANTED_ECHO_BUDGETS dans audit_v7_modularity_loc_budget pour les 6 fichiers souverains V6 transplantés > 900 L.
# 7.0.0.5: Lot V7-08b — Inclusion echo_paths.py dans extra_files et ajout des 5 gardes AST V7 (#11 étagement 3->2->1->0, #12 encapsulation inter-modules, #13 budget LOC, #14 anti-bloat DEFAULT_*, #15 parité doc 7.0.0.X).
# 7.0.0.4: Lot V7-08 — Inclusion de 14-owui-libs/echo_scheduler.py dans extra_files.

from __future__ import annotations

import ast
import os
import py_compile
import re
import subprocess
import sys
import tokenize
from io import StringIO
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = ROOT / "14-owui-libs"
ENGINES_DIR = LIBS_DIR / "engines"

MAX_LOC_ENGINE_FILE = 550
V7_MAX_LOC_ECHO_SERVER_PY = 900
V7_MAX_LOC_V7_UI_SVELTE = 600
# Préfixes Zone A transplantés intacts depuis V6 (exemptés du plafond 600 L et fetch direct #11/#13).
_V7_ZONE_A_LEGACY_EXEMPT_PREFIXES: tuple[str, ...] = (
    "lib/apis/echo/",
    "lib/components/echo/",
    "lib/utils/echo/",
    "lib/components/chat/Settings/llm_auth/",
    "lib/components/admin/Settings/EchoAdminModels.svelte",
    "lib/components/chat/Messages/EchoCompactionBoundary.svelte",
    "lib/components/chat/Settings/LlmAuth.svelte",
    "lib/utils/echoPrint.ts",
    "lib/utils/remoteKeyboard.ts",
)
# Plafonds nominatifs anti-croissance (Option A V7-09) pour les 6 fichiers souverains V6 transplantés > 900 L.
_V7_LOC_TRANSPLANTED_ECHO_BUDGETS: dict[str, int] = {
    "echo/storage.py": 1120,
    "echo/channels_service.py": 2340,
    "echo/routers/codex.py": 2030,
    "echo/routers/cognition.py": 1680,
    "echo/routers/telemetry.py": 1350,
    "echo/routers/terminals.py": 1100,
}
_V7_HEADER_VERSION_RE = re.compile(r"(?m)^(?:version:|VERSION\s*:)\s*(7\.0\.0\.\d+)\s*$")
_V7_DEFAULT_CONST_RE = re.compile(r"^_?(?:[A-Z0-9_]*_)?DEFAULT_[A-Z0-9_]+$")
_V7_DIRECT_FETCH_RE = re.compile(r"(?<![A-Za-z0-9_])fetch\s*\(")
_V7_ECHO_MODULE_PREFIXES = ("echo_", "engines", "echo_server")
_V7_DEFAULT_CONST_EXEMPT_FILES = frozenset({"echo_host_store.py", "echo_constants.py"})
# Pont audio legacy V6 (v6.68.20.1) hébergeant APIRouter jusqu'à son découplage en V7-10.
_V7_LAYER_APIROUTER_LEGACY_EXEMPT = frozenset({"echo_audio.py"})
# Fichiers souverains V6 transplantés lisant exclusivement session.db / audit.db / engine-*.db en RO (jamais webui.db).
_V7_LAYER_SQLITE3_TRANSPLANTED_ECHO_EXEMPT = frozenset(
    {"echo/chat_windowing.py", "echo/routers/telemetry.py"}
)
FORBIDDEN_LITERALS_OUTSIDE_CONTINUITY = (
    "thoughtSignature",
    "context_engineering_is_the_way_to_go",
    "skip_thought_signature_validator",
)
FORBIDDEN_UI_ENGINE_ID_LITERALS = (
    '"gemini-codeassist"',
    "'gemini-codeassist'",
    '"gemini-aistudio"',
    "'gemini-aistudio'",
    '"ollama-client"',
    "'ollama-client'",
    '"openai-compat"',
    "'openai-compat'",
    '"microsoft-edgetts"',
    "'microsoft-edgetts'",
    '"gemini-vertex"',
    "'gemini-vertex'",
)
CONTINUITY_ALLOWED = (ENGINES_DIR / "_gemini_shared" / "continuity.py").resolve()


def audit_ui_engine_agnosticism(errors: list[str]) -> int:
    """Verifie qu'aucun composant UI de configuration LLM ne contient d'ID moteur code en dur."""
    targets: list[Path] = [
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "LlmAuth.svelte",
    ]
    llm_auth_dir = ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth"
    if llm_auth_dir.is_dir():
        targets.extend(sorted(p for p in llm_auth_dir.rglob("*") if p.is_file() and p.suffix in {".svelte", ".ts"}))

    for tf in targets:
        if not tf.exists():
            errors.append(f"MISSING_UI_ENGINE_AGNOSTIC_TARGET: {tf.relative_to(ROOT)}")
            continue
        text = tf.read_text(encoding="utf-8")
        rel = tf.relative_to(ROOT)
        for lit in FORBIDDEN_UI_ENGINE_ID_LITERALS:
            if lit in text:
                errors.append(f"UI_ENGINE_ID_LEAK {lit}: {rel}")
    return len(targets)


FORBIDDEN_ECHO_BACKEND_PREFIXES = (
    "open_webui.models",
    "open_webui.internal.db",
    "open_webui.config",
    "sqlalchemy",
)


def _is_forbidden_echo_backend_import(target: str) -> bool:
    return any(target == prefix or target.startswith(f"{prefix}.") for prefix in FORBIDDEN_ECHO_BACKEND_PREFIXES)


def audit_echo_backend_orm_boundary(echo_dir: Path, errors: list[str], base_root: Path | None = None) -> int:
    """Pass #8 : interdit open_webui.{models,internal.db,config} et sqlalchemy dans open_webui/echo/."""
    if not echo_dir.is_dir():
        return 0
    rel_root = base_root or ROOT
    scanned = 0
    for pyf in sorted(echo_dir.rglob("*.py")):
        if "__pycache__" in pyf.relative_to(echo_dir).parts:
            continue
        scanned += 1
        try:
            rel_posix = pyf.relative_to(rel_root).as_posix()
        except ValueError:
            rel_posix = pyf.as_posix()
        try:
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
        except (OSError, SyntaxError) as exc:
            errors.append(f"ECHO_BACKEND_ORM_IMPORT_PARSE_ERROR: {rel_posix}: {exc}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_echo_backend_import(alias.name):
                        errors.append(f"ECHO_BACKEND_ORM_IMPORT_FORBIDDEN: {rel_posix}:{node.lineno} ({alias.name})")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if _is_forbidden_echo_backend_import(mod):
                    errors.append(f"ECHO_BACKEND_ORM_IMPORT_FORBIDDEN: {rel_posix}:{node.lineno} ({mod})")
            elif isinstance(node, ast.Call):
                fn = node.func
                fname = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if fname in ("import_module", "__import__") and node.args:
                    arg0 = node.args[0]
                    if (
                        isinstance(arg0, ast.Constant)
                        and isinstance(arg0.value, str)
                        and _is_forbidden_echo_backend_import(arg0.value)
                    ):
                        errors.append(f"ECHO_BACKEND_ORM_IMPORT_FORBIDDEN: {rel_posix}:{node.lineno} ({arg0.value})")
    return scanned


_FE_COMMENT_OR_STRING_RE = re.compile(
    r"(?P<str>'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`)"
    r"|(?P<comment><!--[\s\S]*?-->|/\*[\s\S]*?\*/|//[^\n]*)"
)
_FE_IMPORT_FROM_RE = re.compile(
    r"""\b(?:import|export)(?:\s+type)?\s+[*{}\w\s,$]+?\bfrom\s+['"]([^'"]+)['"]"""
)
_FE_SIDE_EFFECT_IMPORT_RE = re.compile(r"""\bimport\s+['"]([^'"]+)['"]""")
_FE_DYNAMIC_IMPORT_RE = re.compile(r"""\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)""")


def _strip_frontend_comments(source: str) -> str:
    return _FE_COMMENT_OR_STRING_RE.sub(
        lambda m: m.group("str") if m.group("str") is not None else "",
        source,
    )


def _extract_frontend_import_specs(source: str) -> list[str]:
    clean = _strip_frontend_comments(source)
    specs: list[str] = []
    for pat in (_FE_IMPORT_FROM_RE, _FE_SIDE_EFFECT_IMPORT_RE, _FE_DYNAMIC_IMPORT_RE):
        specs.extend(pat.findall(clean))
    return specs


def audit_echo_frontend_apache2_boundary(
    webui_src: Path,
    errors: list[str],
    base_root: Path | None = None,
) -> int:
    root_ref = base_root if base_root is not None else ROOT
    sovereign_dirs = (
        webui_src / "lib" / "components" / "echo",
        webui_src / "lib" / "apis" / "echo",
        webui_src / "lib" / "stores" / "echo",
        webui_src / "lib" / "utils" / "echo",
        webui_src / "lib" / "components" / "chat" / "Settings" / "llm_auth",
    )
    sovereign_singles = (
        webui_src / "lib" / "utils" / "echoPrint.ts",
        webui_src / "lib" / "utils" / "remoteKeyboard.ts",
        webui_src / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte",
        webui_src / "lib" / "components" / "chat" / "Messages" / "EchoCompactionBoundary.svelte",
        webui_src / "lib" / "components" / "chat" / "Settings" / "LlmAuth.svelte",
        webui_src / "lib" / "components" / "icons" / "AiChip.svelte",
        webui_src / "routes" / "(app)" / "workspace" / "desktop" / "+page.svelte",
        webui_src / "routes" / "(app)" / "workspace" / "vault" / "+page.svelte",
        webui_src / "routes" / "(app)" / "workspace" / "meta-artifacts" / "+page.svelte",
        webui_src / "service-worker.ts",
    )
    exts = {".svelte", ".ts", ".js"}
    targets_map: dict[Path, Path] = {}
    for sdir in sovereign_dirs:
        if sdir.is_dir():
            for fpath in sorted(sdir.rglob("*")):
                if fpath.is_file() and fpath.suffix in exts:
                    targets_map[fpath.resolve()] = fpath
    for fpath in sovereign_singles:
        if fpath.is_file() and fpath.suffix in exts:
            targets_map[fpath.resolve()] = fpath

    # Pass #9 V7 : vérifie SPDX Apache-2.0 sur 100 % de 16-docker-echo-webui/src/
    all_spdx_scanned = 0
    if webui_src.is_dir():
        for fpath in sorted(webui_src.rglob("*")):
            if fpath.is_file() and fpath.suffix in exts:
                all_spdx_scanned += 1
                try:
                    rel_spdx = fpath.resolve().relative_to(root_ref.resolve()).as_posix()
                except ValueError:
                    rel_spdx = fpath.as_posix()
                try:
                    header_all = "\n".join(fpath.read_text(encoding="utf-8").splitlines()[:10])
                except OSError as exc:
                    errors.append(f"ECHO_FRONTEND_READ_ERROR: {rel_spdx}: {exc}")
                    continue
                if "SPDX-License-Identifier: Apache-2.0" not in header_all:
                    errors.append(f"ECHO_FRONTEND_MISSING_APACHE_SPDX: {rel_spdx}")

    sovereign_set = set(targets_map.keys())
    components_dir = (webui_src / "lib" / "components").resolve()
    llm_auth_dir = (webui_src / "lib" / "components" / "chat" / "Settings" / "llm_auth").resolve()
    llm_auth_singles = {
        (webui_src / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte").resolve(),
        (webui_src / "lib" / "components" / "chat" / "Settings" / "LlmAuth.svelte").resolve(),
    }

    scanned = 0
    for resolved, fpath in sorted(targets_map.items(), key=lambda kv: kv[0].as_posix()):
        scanned += 1
        try:
            rel_posix = fpath.resolve().relative_to(root_ref.resolve()).as_posix()
        except ValueError:
            rel_posix = fpath.as_posix()
        try:
            text = fpath.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"ECHO_FRONTEND_READ_ERROR: {rel_posix}: {exc}")
            continue

        header = "\n".join(text.splitlines()[:10])
        if "SPDX-License-Identifier: Apache-2.0" not in header:
            errors.append(f"ECHO_FRONTEND_MISSING_APACHE_SPDX: {rel_posix}")

        is_llm_auth = (
            resolved in llm_auth_singles
            or resolved == llm_auth_dir
            or llm_auth_dir in resolved.parents
        )
        for spec in _extract_frontend_import_specs(text):
            if spec.startswith("$lib/components/"):
                allowed = spec.startswith("$lib/components/echo/") or (
                    is_llm_auth and spec.startswith("$lib/components/chat/Settings/llm_auth/")
                )
                if not allowed:
                    errors.append(f"ECHO_FRONTEND_OWUI_COMPONENT_IMPORT_FORBIDDEN: {rel_posix} ({spec})")
            elif spec.startswith("./") or spec.startswith("../"):
                raw_cand = (fpath.parent / spec).resolve()
                candidates = [raw_cand]
                if not raw_cand.suffix:
                    candidates.extend(
                        [
                            raw_cand.with_suffix(".svelte"),
                            raw_cand.with_suffix(".ts"),
                            raw_cand.with_suffix(".js"),
                            raw_cand / "index.ts",
                            raw_cand / "index.js",
                        ]
                    )
                under_components = any(
                    c == components_dir or components_dir in c.parents for c in candidates
                )
                if under_components:
                    is_allowed = any(
                        c in sovereign_set
                        or (is_llm_auth and (c == llm_auth_dir or llm_auth_dir in c.parents))
                        for c in candidates
                    )
                    if not is_allowed:
                        errors.append(
                            f"ECHO_FRONTEND_OWUI_COMPONENT_IMPORT_FORBIDDEN: {rel_posix} ({spec})"
                        )
    return max(scanned, all_spdx_scanned)


def _collect_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            found.add(f"{'.' * node.level}{mod}")
    return found


def _ast_receiver_name(expr: ast.AST) -> str:
    """Extrait une chaîne représentative d'un récepteur d'appel AST."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        prefix = _ast_receiver_name(expr.value)
        return f"{prefix}.{expr.attr}" if prefix else expr.attr
    if isinstance(expr, ast.Call):
        return _ast_receiver_name(expr.func)
    if isinstance(expr, ast.Subscript):
        return _ast_receiver_name(expr.value)
    return ""


def audit_no_legacy_events_status(repo_root: Path, errors: list[str]) -> int:
    """Pass #10 : interdit les appels legacy .status() sur EchoEvents hors echo_events.py."""
    target_dirs = (
        "10-owui-pipes",
        "11-owui-filters",
        "12-owui-tools",
        "13-owui-actions",
        "14-owui-libs",
    )
    excluded = (repo_root / "14-owui-libs" / "echo_events.py").resolve()
    scanned = 0
    for dname in target_dirs:
        bdir = repo_root / dname
        if not bdir.is_dir():
            continue
        for pyf in sorted(bdir.rglob("*.py")):
            if "__pycache__" in pyf.relative_to(repo_root).parts:
                continue
            if pyf.resolve() == excluded:
                continue
            rel_posix = pyf.relative_to(repo_root).as_posix()
            try:
                tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            except (OSError, SyntaxError) as exc:
                errors.append(f"LEGACY_EVENTS_STATUS_PARSE_ERROR: {rel_posix}: {exc}")
                continue
            scanned += 1
            imports_events = False
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    if any("echo_events" in alias.name for alias in node.names):
                        imports_events = True
                        break
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if "echo_events" in mod or any(alias.name == "EchoEvents" for alias in node.names):
                        imports_events = True
                        break
            if not imports_events:
                continue
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "status"
                ):
                    recv = _ast_receiver_name(node.func.value)
                    if "event" in recv.lower():
                        errors.append(
                            f"LEGACY_EVENTS_STATUS_FORBIDDEN: {rel_posix}:{node.lineno} ({recv}.status)"
                        )
    return scanned


def _strip_frontend_comments_and_strings(source: str) -> str:
    return _FE_COMMENT_OR_STRING_RE.sub(" ", source)


def _extract_v7_version(py_file: Path) -> str | None:
    try:
        head = py_file.read_text(encoding="utf-8", errors="ignore")[:1500]
    except OSError:
        return None
    match = _V7_HEADER_VERSION_RE.search(head)
    return match.group(1) if match else None


def _is_v7_echo_module_name(mod_name: str) -> bool:
    if not mod_name:
        return False
    parts = mod_name.split(".")
    return any(p.startswith(_V7_ECHO_MODULE_PREFIXES) for p in parts)


def _iter_v7_python_targets(repo_root: Path, *, include_host_store: bool = True) -> list[Path]:
    """Liste les fichiers Python V7 (14-owui-libs/ en 7.0.0.X et backend/echo_server/)."""
    targets: list[Path] = []
    libs_dir = repo_root / "14-owui-libs"
    if libs_dir.is_dir():
        for pyf in sorted(libs_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            if not include_host_store and pyf.name in _V7_DEFAULT_CONST_EXEMPT_FILES:
                continue
            if _extract_v7_version(pyf) is not None:
                targets.append(pyf)
    echo_server_dir = repo_root / "16-docker-echo-webui" / "backend" / "echo_server"
    if echo_server_dir.is_dir():
        for pyf in sorted(echo_server_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            targets.append(pyf)
    return targets


def _extract_dunder_all_names(tree: ast.Module) -> set[str]:
    exported: set[str] = set()
    for stmt in tree.body:
        target_name = ""
        value: ast.AST | None = None
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name) and t.id == "__all__":
                    target_name = "__all__"
                    value = stmt.value
                    break
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == "__all__":
                target_name = "__all__"
                value = stmt.value
        if target_name == "__all__" and isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    exported.add(elt.value)
    return exported


def audit_v7_layered_architecture(repo_root: Path, errors: list[str]) -> int:
    """Pass #11 : vérifie l'étagement unidirectionnel V7 (3 -> 2 -> 1 -> 0)."""
    scanned = 0
    # 1. 14-owui-libs/ interdit echo_server et fastapi.APIRouter
    libs_dir = repo_root / "14-owui-libs"
    if libs_dir.is_dir():
        for pyf in sorted(libs_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            rel = pyf.relative_to(repo_root).as_posix()
            try:
                tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            except (OSError, SyntaxError) as exc:
                errors.append(f"V7_LAYER_PARSE_ERROR: {rel}: {exc}")
                continue
            scanned += 1
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "echo_server" or alias.name.startswith(("echo_server.", "backend.echo_server")):
                            errors.append(f"V7_LAYER_LIBS_ECHO_SERVER_IMPORT: {rel}:{node.lineno} ({alias.name})")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod == "echo_server" or mod.startswith(("echo_server.", "backend.echo_server")):
                        errors.append(f"V7_LAYER_LIBS_ECHO_SERVER_IMPORT: {rel}:{node.lineno} ({mod})")
                    elif mod == "fastapi" or mod.startswith("fastapi."):
                        if pyf.name not in _V7_LAYER_APIROUTER_LEGACY_EXEMPT and any(
                            alias.name == "APIRouter" for alias in node.names
                        ):
                            errors.append(f"V7_LAYER_LIBS_APIROUTER_FORBIDDEN: {rel}:{node.lineno}")
                elif (
                    isinstance(node, ast.Attribute)
                    and node.attr == "APIRouter"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "fastapi"
                    and pyf.name not in _V7_LAYER_APIROUTER_LEGACY_EXEMPT
                ):
                    errors.append(f"V7_LAYER_LIBS_APIROUTER_FORBIDDEN: {rel}:{node.lineno}")

    # 2. backend/echo_server/ interdit sqlite3 et appel/import direct open_webui_db
    echo_server_dir = repo_root / "16-docker-echo-webui" / "backend" / "echo_server"
    if echo_server_dir.is_dir():
        for pyf in sorted(echo_server_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            rel = pyf.relative_to(repo_root).as_posix()
            rel_server = pyf.relative_to(echo_server_dir).as_posix()
            sqlite3_exempt = rel_server in _V7_LAYER_SQLITE3_TRANSPLANTED_ECHO_EXEMPT
            try:
                tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            except (OSError, SyntaxError) as exc:
                errors.append(f"V7_LAYER_PARSE_ERROR: {rel}: {exc}")
                continue
            scanned += 1
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if not sqlite3_exempt and (alias.name == "sqlite3" or alias.name.startswith("sqlite3.")):
                            errors.append(f"V7_LAYER_SERVER_SQLITE3_FORBIDDEN: {rel}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if not sqlite3_exempt and (mod == "sqlite3" or mod.startswith("sqlite3.")):
                        errors.append(f"V7_LAYER_SERVER_SQLITE3_FORBIDDEN: {rel}:{node.lineno}")
                    if any(alias.name == "open_webui_db" for alias in node.names):
                        errors.append(f"V7_LAYER_SERVER_OPEN_WEBUI_DB_FORBIDDEN: {rel}:{node.lineno}")
                elif isinstance(node, ast.Name) and node.id == "open_webui_db":
                    errors.append(f"V7_LAYER_SERVER_OPEN_WEBUI_DB_FORBIDDEN: {rel}:{node.lineno}")
                elif isinstance(node, ast.Attribute) and node.attr == "open_webui_db":
                    errors.append(f"V7_LAYER_SERVER_OPEN_WEBUI_DB_FORBIDDEN: {rel}:{node.lineno}")

    # 3. 16-docker-echo-webui/src/**/*.svelte interdit tout appel direct fetch( (hors Zone A legacy)
    v7_ui_dir = repo_root / "16-docker-echo-webui" / "v7_ui"
    if not v7_ui_dir.is_dir():
        v7_ui_dir = repo_root / "16-docker-echo-webui" / "src"
    if v7_ui_dir.is_dir():
        for sf in sorted(v7_ui_dir.rglob("*.svelte")):
            rel_ui = sf.relative_to(v7_ui_dir).as_posix()
            if _is_v7_zone_a_legacy(rel_ui):
                continue
            rel = sf.relative_to(repo_root).as_posix()
            try:
                raw = sf.read_text(encoding="utf-8")
            except OSError as exc:
                errors.append(f"V7_LAYER_SVELTE_READ_ERROR: {rel}: {exc}")
                continue
            scanned += 1
            clean = _strip_frontend_comments_and_strings(raw)
            match = _V7_DIRECT_FETCH_RE.search(clean)
            if match:
                lineno = clean.count("\n", 0, match.start()) + 1
                errors.append(f"V7_LAYER_SVELTE_DIRECT_FETCH_FORBIDDEN: {rel}:{lineno}")
    return scanned


def audit_v7_no_private_cross_module_access(repo_root: Path, errors: list[str]) -> int:
    """Pass #12 : interdit tout accès module._priv ou Symbole._priv inter-modules ECHO dans V7."""
    targets = _iter_v7_python_targets(repo_root, include_host_store=True)
    scanned = 0
    for pyf in targets:
        rel = pyf.relative_to(repo_root).as_posix()
        try:
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
        except (OSError, SyntaxError) as exc:
            errors.append(f"V7_PRIVATE_ACCESS_PARSE_ERROR: {rel}: {exc}")
            continue
        scanned += 1
        echo_imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_v7_echo_module_name(alias.name):
                        bound = alias.asname or alias.name.split(".")[0]
                        echo_imported_names.add(bound)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level > 0 or _is_v7_echo_module_name(mod):
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        bound = alias.asname or alias.name
                        echo_imported_names.add(bound)
        if not echo_imported_names:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in echo_imported_names
                and node.value.id not in ("self", "cls")
                and node.attr.startswith("_")
                and not node.attr.startswith("__")
            ):
                errors.append(
                    f"V7_PRIVATE_CROSS_MODULE_ACCESS: {rel}:{node.lineno}: {node.value.id}.{node.attr}"
                )
    return scanned


def audit_v7_modularity_loc_budget(repo_root: Path, errors: list[str]) -> int:
    """Pass #13 : plafonds LOC sur backend/echo_server/*.py (900) et v7_ui/*.svelte (600)."""
    scanned = 0
    echo_server_dir = repo_root / "16-docker-echo-webui" / "backend" / "echo_server"
    if echo_server_dir.is_dir():
        for pyf in sorted(echo_server_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            rel = pyf.relative_to(repo_root).as_posix()
            rel_server = pyf.relative_to(echo_server_dir).as_posix()
            limit = _V7_LOC_TRANSPLANTED_ECHO_BUDGETS.get(rel_server, V7_MAX_LOC_ECHO_SERVER_PY)
            loc = len(pyf.read_text(encoding="utf-8", errors="ignore").splitlines())
            scanned += 1
            if loc > limit:
                errors.append(
                    f"V7_ECHO_SERVER_LOC_BUDGET_EXCEEDED: {rel} ({loc} > {limit})"
                )
    v7_ui_dir = repo_root / "16-docker-echo-webui" / "v7_ui"
    if not v7_ui_dir.is_dir():
        v7_ui_dir = repo_root / "16-docker-echo-webui" / "src"
    if v7_ui_dir.is_dir():
        for sf in sorted(v7_ui_dir.rglob("*.svelte")):
            rel_ui = sf.relative_to(v7_ui_dir).as_posix()
            if _is_v7_zone_a_legacy(rel_ui):
                continue
            rel = sf.relative_to(repo_root).as_posix()
            loc = len(sf.read_text(encoding="utf-8", errors="ignore").splitlines())
            scanned += 1
            if loc > V7_MAX_LOC_V7_UI_SVELTE:
                errors.append(
                    f"V7_UI_SVELTE_LOC_BUDGET_EXCEEDED: {rel} ({loc} > {V7_MAX_LOC_V7_UI_SVELTE})"
                )
    return scanned


def audit_v7_no_single_use_default_constants(repo_root: Path, errors: list[str]) -> int:
    """Pass #14 : rejette les constantes DEFAULT_* utilisées <= 1 fois hors __all__ (echo_host_store exempté)."""
    targets = _iter_v7_python_targets(repo_root, include_host_store=False)
    scanned = 0
    for pyf in targets:
        rel = pyf.relative_to(repo_root).as_posix()
        try:
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
        except (OSError, SyntaxError) as exc:
            errors.append(f"V7_DEFAULT_CONST_PARSE_ERROR: {rel}: {exc}")
            continue
        scanned += 1
        exported = _extract_dunder_all_names(tree)
        load_counts: dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                load_counts[node.id] = load_counts.get(node.id, 0) + 1
        for stmt in tree.body:
            assigned: list[tuple[str, int]] = []
            if isinstance(stmt, ast.Assign):
                for t in stmt.targets:
                    if isinstance(t, ast.Name):
                        assigned.append((t.id, stmt.lineno))
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                assigned.append((stmt.target.id, stmt.lineno))
            for name, lineno in assigned:
                if name in exported:
                    continue
                if _V7_DEFAULT_CONST_RE.match(name):
                    uses = load_counts.get(name, 0)
                    if uses <= 1:
                        errors.append(
                            f"V7_SINGLE_USE_DEFAULT_CONSTANT: {rel}:{lineno}: {name} (uses={uses})"
                        )
    return scanned


def audit_v7_docs_version_parity(repo_root: Path, errors: list[str]) -> int:
    """Pass #15 : vérifie que chaque module 7.0.0.X est référencé avec sa version exacte dans son AGENTS.md local."""
    checks: list[tuple[Path, str, Path]] = []
    libs_dir = repo_root / "14-owui-libs"
    libs_agents = libs_dir / "AGENTS.md"
    if libs_dir.is_dir():
        for pyf in sorted(libs_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            ver = _extract_v7_version(pyf)
            if ver is not None:
                checks.append((pyf, ver, libs_agents))

    echo_server_dir = repo_root / "16-docker-echo-webui" / "backend" / "echo_server"
    if echo_server_dir.is_dir():
        server_agents = echo_server_dir / "AGENTS.md"
        if not server_agents.is_file():
            server_agents = repo_root / "16-docker-echo-webui" / "AGENTS.md"
        for pyf in sorted(echo_server_dir.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            ver = _extract_v7_version(pyf)
            if ver is not None:
                checks.append((pyf, ver, server_agents))

    audit_py = repo_root / "ci" / "audit_kiss_ssot.py"
    if audit_py.is_file():
        audit_ver = _extract_v7_version(audit_py)
        if audit_ver is not None:
            checks.append((audit_py, audit_ver, repo_root / "ci" / "AGENTS.md"))

    agents_cache: dict[Path, str] = {}
    for pyf, ver, agents_path in checks:
        rel = pyf.relative_to(repo_root).as_posix()
        agents_rel = agents_path.relative_to(repo_root).as_posix()
        if agents_path not in agents_cache:
            agents_cache[agents_path] = (
                agents_path.read_text(encoding="utf-8", errors="ignore")
                if agents_path.is_file()
                else ""
            )
        doc_text = agents_cache[agents_path]
        fname_esc = re.escape(pyf.name)
        ver_esc = re.escape(ver)
        # Tolère une courte proximité entre nom de fichier et version sur la même ligne.
        same_line_re = re.compile(
            rf"(?:{fname_esc}[^\n]{{0,120}}?\bv?{ver_esc}\b|\bv?{ver_esc}\b[^\n]{{0,120}}?{fname_esc})"
        )
        if not doc_text or not same_line_re.search(doc_text):
            errors.append(
                f"V7_DOC_VERSION_PARITY_MISSING: {rel}: version {ver} absente ou désynchronisée dans {agents_rel}"
            )
    return len(checks)


def _is_v7_zone_a_legacy(rel_from_src: str) -> bool:
    for prefix in _V7_ZONE_A_LEGACY_EXEMPT_PREFIXES:
        if prefix.endswith("/"):
            if rel_from_src.startswith(prefix):
                return True
        elif rel_from_src == prefix:
            return True
    return False


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


def audit_zero_open_webui_references(repo_root: Path, errors: list[str]) -> int:
    """Pass #16 (V7-16) : garantit zéro référence/import open_webui, sqlalchemy ou alembic résiduel."""
    forbidden_paths = (
        "16-docker-echo-webui/backend/open_webui",
        "16-docker-echo-webui/UPSTREAM_LOCK.json",
        "16-docker-echo-webui/LICENSE_HISTORY",
        "16-docker-echo-webui/pyproject.toml",
    )
    for rel_p in forbidden_paths:
        if (repo_root / rel_p).exists():
            errors.append(f"OPEN_WEBUI_LEGACY_PATH_PRESENT: {rel_p}")

    pkg_json = repo_root / "16-docker-echo-webui" / "package.json"
    if pkg_json.is_file():
        pkg_text = pkg_json.read_text(encoding="utf-8", errors="ignore")
        if "open-webui" in pkg_text:
            errors.append("OPEN_WEBUI_PACKAGE_JSON_LEAK: 16-docker-echo-webui/package.json")

    excluded_parts = {".git", ".tmp_audit", "node_modules", "__pycache__"}
    self_resolved = (repo_root / "ci" / "audit_kiss_ssot.py").resolve()
    no_orm_prefix_re = re.compile(r"^1[0-6]-")
    scanned = 0
    for pyf in sorted(repo_root.rglob("*.py")):
        rel_parts = pyf.relative_to(repo_root).parts
        if any(part in excluded_parts or part.startswith(".venv") for part in rel_parts):
            continue
        if pyf.resolve() == self_resolved:
            continue
        rel = pyf.relative_to(repo_root).as_posix()
        try:
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
        except (OSError, SyntaxError) as exc:
            errors.append(f"OPEN_WEBUI_AST_PARSE_ERROR: {rel}: {exc}")
            continue
        scanned += 1
        in_core_echo = bool(rel_parts and no_orm_prefix_re.match(rel_parts[0]))
        doc_ids = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "open_webui" or alias.name.startswith("open_webui."):
                        errors.append(f"ZERO_OWUI_IMPORT_FORBIDDEN: {rel}:{node.lineno} ({alias.name})")
                    elif in_core_echo and (
                        alias.name in ("sqlalchemy", "alembic")
                        or alias.name.startswith(("sqlalchemy.", "alembic."))
                    ):
                        errors.append(f"ZERO_OWUI_ORM_IMPORT_FORBIDDEN: {rel}:{node.lineno} ({alias.name})")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "open_webui" or mod.startswith("open_webui."):
                    errors.append(f"ZERO_OWUI_IMPORT_FORBIDDEN: {rel}:{node.lineno} ({mod})")
                elif in_core_echo and (
                    mod in ("sqlalchemy", "alembic")
                    or mod.startswith(("sqlalchemy.", "alembic."))
                ):
                    errors.append(f"ZERO_OWUI_ORM_IMPORT_FORBIDDEN: {rel}:{node.lineno} ({mod})")
            elif isinstance(node, ast.Call):
                fn = node.func
                fname = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if fname in ("import_module", "__import__") and node.args:
                    arg0 = node.args[0]
                    if (
                        isinstance(arg0, ast.Constant)
                        and isinstance(arg0.value, str)
                        and (arg0.value == "open_webui" or arg0.value.startswith("open_webui."))
                    ):
                        errors.append(f"ZERO_OWUI_DYNAMIC_IMPORT_FORBIDDEN: {rel}:{node.lineno} ({arg0.value})")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in doc_ids
                and ("/open_webui/" in node.value or "\\open_webui\\" in node.value)
            ):
                errors.append(f"ZERO_OWUI_PATH_LITERAL_FORBIDDEN: {rel}:{node.lineno}")
    return scanned


def main() -> int:
    errors: list[str] = []
    engine_files = sorted(ENGINES_DIR.rglob("*.py"))
    satellite_files = [
        LIBS_DIR / "echo_ingestion.py",
        LIBS_DIR / "echo_session_resume.py",
        LIBS_DIR / "echo_desktop_lib.py",
    ]
    tool_files = sorted((ROOT / "12-owui-tools").glob("*.py"))
    filter_files = sorted((ROOT / "11-owui-filters").glob("*.py"))
    action_files = sorted((ROOT / "13-owui-actions").glob("*.py"))
    event_files = sorted((ROOT / "15-owui-events").glob("*.py"))
    extra_files = [
        LIBS_DIR / "echo_rag.py",
        LIBS_DIR / "echo_constants.py",
        LIBS_DIR / "echo_paths.py",
        LIBS_DIR / "echo_crypto.py",
        LIBS_DIR / "echo_db_schema.py",
        LIBS_DIR / "echo_host_store.py",
        LIBS_DIR / "echo_net_safety.py",
        LIBS_DIR / "echo_http.py",
        LIBS_DIR / "echo_tool_specs.py",
        LIBS_DIR / "echo_turn_engine.py",
        LIBS_DIR / "echo_scheduler.py",
        LIBS_DIR / "migrations" / "011_multi_engine_and_four_dbs.py",
        LIBS_DIR / "migrations" / "012_canonicalize_engine_credentials.py",
        LIBS_DIR / "migrations" / "013_drop_legacy_auth_data.py",
        LIBS_DIR / "echo_state_manager.py",
        LIBS_DIR / "echo_session_clone.py",
        LIBS_DIR / "echo_session_gc.py",
        LIBS_DIR / "echo_terminals.py",
        ROOT / "10-owui-pipes" / "echo_orchestrator.py",
        LIBS_DIR / "echo_subagent_hub.py",
        LIBS_DIR / "echo_core.py",
        LIBS_DIR / "echo_audio.py",
        LIBS_DIR / "echo_ui.py",
        LIBS_DIR / "echo_window_manager.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "models_admin.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "llm_auth.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "cognition.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "codex.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "meta_artifacts.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "wm.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "channels_service.py",
        ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "storage.py",
        ROOT / "20-docker-admin-manager" / "routes" / "routes.py",
        ROOT / "20-docker-admin-manager" / "services" / "semantic_pruning.py",
        ROOT / "27-docker-user-manager" / "services" / "export_service.py",
        *satellite_files,
        *tool_files,
        *filter_files,
        *action_files,
        *event_files,
    ]
    lot5_files = {
        (LIBS_DIR / "echo_window_manager.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "models_admin.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "llm_auth.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "cognition.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "codex.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "meta_artifacts.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "routers" / "wm.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "channels_service.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "storage.py").resolve(),
        (ROOT / "20-docker-admin-manager" / "routes" / "routes.py").resolve(),
        (ROOT / "20-docker-admin-manager" / "services" / "semantic_pruning.py").resolve(),
        (ROOT / "27-docker-user-manager" / "services" / "export_service.py").resolve(),
    }
    strict_ssot_files = {
        (LIBS_DIR / "echo_db_schema.py").resolve(),
        (LIBS_DIR / "migrations" / "011_multi_engine_and_four_dbs.py").resolve(),
        (LIBS_DIR / "migrations" / "012_canonicalize_engine_credentials.py").resolve(),
        (LIBS_DIR / "migrations" / "013_drop_legacy_auth_data.py").resolve(),
        (LIBS_DIR / "echo_state_manager.py").resolve(),
        (LIBS_DIR / "echo_session_clone.py").resolve(),
        (LIBS_DIR / "echo_session_gc.py").resolve(),
        (ROOT / "10-owui-pipes" / "echo_orchestrator.py").resolve(),
        (LIBS_DIR / "echo_subagent_hub.py").resolve(),
        (LIBS_DIR / "echo_core.py").resolve(),
        (LIBS_DIR / "echo_audio.py").resolve(),
        (LIBS_DIR / "echo_ui.py").resolve(),
        (ROOT / "11-owui-filters" / "build_environment_domain.py").resolve(),
        (ROOT / "11-owui-filters" / "conversation_rag_filter.py").resolve(),
        (ROOT / "11-owui-filters" / "new_context_filter.py").resolve(),
        (ROOT / "11-owui-filters" / "context_compaction_filter.py").resolve(),
        (ROOT / "11-owui-filters" / "context_gauge_filter.py").resolve(),
        *lot5_files,
        *(f.resolve() for f in satellite_files),
        *(f.resolve() for f in tool_files),
    }
    no_legacy_model_alias_files = {
        *lot5_files,
        *(f.resolve() for f in satellite_files),
        *(f.resolve() for f in tool_files),
    }
    ui_lot6_files = [
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "apis" / "echo" / "llm_auth.ts",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "apis" / "echo" / "models_admin.ts",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "stores" / "echo" / "index.ts",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "admin" / "AdminSettings.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "LlmAuth.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "registry.ts",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "EngineCard.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "SecretFieldsAuth.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "PkceSshAuth.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "EngineQuotaPanel.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "settings" / "Audio.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "settings" / "EchoSettingsModal.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "MessageInput" / "ModelSelector.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "echo" / "EchoContextGauge.svelte",
    ]
    all_files = engine_files + [f for f in extra_files if f.exists()]
    no_legacy_auth_files = {f.resolve() for f in all_files}

    if not engine_files:
        print("FAIL: aucun fichier trouve dans 14-owui-libs/engines/")
        return 1

    # 0. Extinction definitive des modules legacy echo_auth.py et echo_gemini_client.py
    if (LIBS_DIR / "echo_auth.py").exists():
        errors.append("LEGACY_AUTH_FILE_PRESENT: 14-owui-libs/echo_auth.py")
    if (LIBS_DIR / "echo_gemini_client.py").exists():
        errors.append("LEGACY_CLIENT_FILE_PRESENT: 14-owui-libs/echo_gemini_client.py")

    # 1. py_compile
    for f in all_files:
        try:
            py_compile.compile(str(f), doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append(f"py_compile: {f.relative_to(ROOT)}: {exc}")

    # 2. Budget LOC, etancheite signatures & isolation inter-moteurs
    for f in engine_files:
        text = f.read_text(encoding="utf-8")
        loc = len(text.splitlines())
        rel = f.relative_to(ROOT)
        if loc > MAX_LOC_ENGINE_FILE:
            errors.append(f"LOC>{MAX_LOC_ENGINE_FILE}: {rel} ({loc} lignes)")

        if f.resolve() != CONTINUITY_ALLOWED:
            for lit in FORBIDDEN_LITERALS_OUTSIDE_CONTINUITY:
                if lit in text:
                    errors.append(f"SSOT_LEAK '{lit}': {rel}")

        imports = _collect_imports(f)
        rel_parts = f.relative_to(ENGINES_DIR).parts
        if rel_parts and rel_parts[0] == "gemini_aistudio":
            for imp in imports:
                if "gemini_codeassist" in imp or "gemini_vertex" in imp or "ollama_client" in imp or "openai_compat" in imp:
                    errors.append(f"ISOLATION_BREACH: {rel} importe {imp}")
        elif rel_parts and rel_parts[0] == "gemini_codeassist":
            for imp in imports:
                if "gemini_aistudio" in imp or "gemini_vertex" in imp or "ollama_client" in imp or "openai_compat" in imp:
                    errors.append(f"ISOLATION_BREACH: {rel} importe {imp}")
        elif rel_parts and rel_parts[0] == "gemini_vertex":
            for imp in imports:
                if (
                    "gemini_codeassist" in imp
                    or "gemini_aistudio" in imp
                    or "microsoft_edgetts" in imp
                    or "ollama_client" in imp
                    or "openai_compat" in imp
                ):
                    errors.append(f"ISOLATION_BREACH: {rel} importe {imp}")
        elif rel_parts and rel_parts[0] == "microsoft_edgetts":
            for imp in imports:
                if (
                    "_gemini_shared" in imp
                    or "gemini_codeassist" in imp
                    or "gemini_aistudio" in imp
                    or "gemini_vertex" in imp
                    or "ollama_client" in imp
                    or "openai_compat" in imp
                ):
                    errors.append(f"ISOLATION_BREACH: {rel} importe {imp}")
        elif rel_parts and rel_parts[0] == "ollama_client":
            for imp in imports:
                if (
                    "_gemini_shared" in imp
                    or "gemini_codeassist" in imp
                    or "gemini_aistudio" in imp
                    or "gemini_vertex" in imp
                    or "microsoft_edgetts" in imp
                    or "openai_compat" in imp
                ):
                    errors.append(f"ISOLATION_BREACH: {rel} importe {imp}")
        elif rel_parts and rel_parts[0] == "openai_compat":
            for imp in imports:
                if (
                    "_gemini_shared" in imp
                    or "gemini_codeassist" in imp
                    or "gemini_aistudio" in imp
                    or "gemini_vertex" in imp
                    or "microsoft_edgetts" in imp
                    or "ollama_client" in imp
                ):
                    errors.append(f"ISOLATION_BREACH: {rel} importe {imp}")

    # 2b. Etancheite signatures sur les 5 fichiers critiques Lot 2 (hors commentaires historiques #)
    for f in all_files:
        if f.resolve() in strict_ssot_files:
            text = f.read_text(encoding="utf-8")
            rel = f.relative_to(ROOT)
            code_tokens = [
                tok.string
                for tok in tokenize.generate_tokens(StringIO(text).readline)
                if tok.type != tokenize.COMMENT
            ]
            code_view = " ".join(code_tokens)
            for lit in FORBIDDEN_LITERALS_OUTSIDE_CONTINUITY:
                if lit in code_view:
                    errors.append(f"SSOT_LEAK '{lit}': {rel}")
        if f.resolve() in no_legacy_auth_files:
            rel = f.relative_to(ROOT)
            for imp in _collect_imports(f):
                if "echo_gemini_client" in imp:
                    errors.append(f"LEGACY_IMPORT_BREACH: {rel} importe {imp}")
                if "echo_auth" in imp:
                    errors.append(f"LEGACY_AUTH_IMPORT_BREACH: {rel} importe {imp}")
        if f.resolve() in no_legacy_model_alias_files:
            text = f.read_text(encoding="utf-8")
            rel = f.relative_to(ROOT)
            code_tokens = [
                tok.string
                for tok in tokenize.generate_tokens(StringIO(text).readline)
                if tok.type != tokenize.COMMENT
            ]
            code_view = " ".join(code_tokens)
            for alias_tok in ("MODEL_IMAGE_GEN", "MODEL_DISTILLATION"):
                if alias_tok in code_view:
                    errors.append(f"LEGACY_ALIAS_LEAK '{alias_tok}': {rel}")

    # 3. flake8
    flake_cmd = [
        sys.executable, "-m", "flake8",
        "--select=E9,F63,F7,F82,F401,F841",
        *[str(f) for f in all_files],
    ]
    res = subprocess.run(flake_cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        errors.append(f"flake8 errors:\n{res.stdout}{res.stderr}")

    # 4. Smoke import & decouverte des 4 moteurs (zero cycle d'import)
    env = os.environ.copy()
    code = (
        f"import sys; sys.path.insert(0, {str(LIBS_DIR)!r}); "
        "import engines, echo_rag, echo_constants; "
        "import echo_db_schema; assert echo_db_schema.ECHO_DB_SCHEMA_VERSION == 5, echo_db_schema.ECHO_DB_SCHEMA_VERSION; "
        "ids = sorted(s.engine_id for s in engines.list_engine_specs()); "
        "assert ids == ['gemini-aistudio', 'gemini-codeassist', 'gemini-vertex', 'microsoft-edgetts', 'ollama-client', 'openai-compat'], ids; "
        "assert len(echo_constants.ECHO_MODEL_THINKING_ENUM) == 15, len(echo_constants.ECHO_MODEL_THINKING_ENUM); "
        "assert echo_constants.ECHO_SUBAGENT_ENGINES_REGISTRY['image_gen']['default_model'] == 'MODEL_HEPHAESTUS', echo_constants.ECHO_SUBAGENT_ENGINES_REGISTRY['image_gen']['default_model']; "
        "print('SMOKE_OK', ids)"
    )
    smoke = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)
    if smoke.returncode != 0:
        errors.append(f"SMOKE_IMPORT_FAIL:\n{smoke.stdout}{smoke.stderr}")
    else:
        print(smoke.stdout.strip())

    # 5. Passe UI Lot 6 (zero fuite de signatures ou marqueurs internes)
    for f in ui_lot6_files:
        if not f.exists():
            errors.append(f"MISSING_UI_LOT6: {f.relative_to(ROOT)}")
            continue
        text = f.read_text(encoding="utf-8")
        rel = f.relative_to(ROOT)
        for lit in FORBIDDEN_LITERALS_OUTSIDE_CONTINUITY:
            if lit in text:
                errors.append(f"SSOT_LEAK_UI '{lit}': {rel}")

    # 5b. Garde anti-couplage moteur sur les composants UI de configuration LLM
    audited_ui_agnostic = audit_ui_engine_agnosticism(errors)

    # 6. Garde anti-secret-scanning sur les fichiers Python versionnes (10-*..30-* + ci/no_regress_tests)
    secret_patterns = (
        ("google_api_key", re.compile("AI" + r"za[0-9A-Za-z_-]{20,}")),
        ("google_oauth_secret", re.compile("GOC" + r"SPX-[0-9A-Za-z_-]{10,}")),
        ("google_access_token", re.compile("ya" + r"29\.[0-9A-Za-z_-]{10,}")),
    )
    excluded_parts = {"__pycache__", "node_modules", ".tmp_audit"}
    scan_dirs = [p for p in sorted(ROOT.iterdir()) if p.is_dir() and re.match(r"^[123][0-9]-", p.name)]
    tests_dir = ROOT / "ci" / "no_regress_tests"
    if tests_dir.is_dir():
        scan_dirs.append(tests_dir)
    for sdir in scan_dirs:
        for pyf in sorted(sdir.rglob("*.py")):
            parts = pyf.relative_to(ROOT).parts
            if any(part in excluded_parts or part.startswith(".venv") for part in parts):
                continue
            try:
                content = pyf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = pyf.relative_to(ROOT)
            for line_no, line in enumerate(content.splitlines(), start=1):
                for kind, pat in secret_patterns:
                    if pat.search(line):
                        errors.append(f"SECRET_LITERAL_LEAK: {rel}:{line_no} ({kind})")

    # 7. Garde frontière Apache 2.0 Lot 3 : zéro import open_webui dans 10-owui-pipes..15-owui-events
    echo_boundary_dirs = (
        "10-owui-pipes",
        "11-owui-filters",
        "12-owui-tools",
        "13-owui-actions",
        "14-owui-libs",
        "15-owui-events",
    )
    for dname in echo_boundary_dirs:
        bdir = ROOT / dname
        if not bdir.is_dir():
            continue
        for pyf in sorted(bdir.rglob("*.py")):
            if "__pycache__" in pyf.relative_to(ROOT).parts:
                continue
            try:
                tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            except (OSError, SyntaxError) as exc:
                errors.append(f"OPEN_WEBUI_IMPORT_PARSE_ERROR: {pyf.relative_to(ROOT).as_posix()}: {exc}")
                continue
            rel_posix = pyf.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "open_webui" or alias.name.startswith("open_webui."):
                            errors.append(f"OPEN_WEBUI_IMPORT_FORBIDDEN: {rel_posix}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod == "open_webui" or mod.startswith("open_webui."):
                        errors.append(f"OPEN_WEBUI_IMPORT_FORBIDDEN: {rel_posix}:{node.lineno}")
                elif isinstance(node, ast.Call):
                    fn = node.func
                    fname = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                    if fname in ("import_module", "__import__") and node.args:
                        arg0 = node.args[0]
                        if (
                            isinstance(arg0, ast.Constant)
                            and isinstance(arg0.value, str)
                            and (arg0.value == "open_webui" or arg0.value.startswith("open_webui."))
                        ):
                            errors.append(f"OPEN_WEBUI_IMPORT_FORBIDDEN: {rel_posix}:{node.lineno}")

    # 8. Garde frontière Apache 2.0 Lot 4 : zéro import ORM/models/internal.db/config dans echo_server/echo/
    audit_echo_backend_orm_boundary(ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo", errors)

    # 9. Garde frontière Apache 2.0 Lot 5 : SPDX + zéro import composant hôte OWUI dans Zone A UI
    audited_echo_frontend = audit_echo_frontend_apache2_boundary(
        ROOT / "16-docker-echo-webui" / "src", errors
    )

    # 10. Garde protocole EchoEvents : zéro appel legacy .status() hors echo_events.py
    audited_events_status = audit_no_legacy_events_status(ROOT, errors)

    # 11..16. Gardes mécaniques AST V7 (V7-08b + V7-16)
    audited_v7_layers = audit_v7_layered_architecture(ROOT, errors)
    audited_v7_priv = audit_v7_no_private_cross_module_access(ROOT, errors)
    audited_v7_loc = audit_v7_modularity_loc_budget(ROOT, errors)
    audited_v7_defaults = audit_v7_no_single_use_default_constants(ROOT, errors)
    audited_v7_doc_parity = audit_v7_docs_version_parity(ROOT, errors)
    audited_v7_zero_owui = audit_zero_open_webui_references(ROOT, errors)

    print(
        f"Audited {len(engine_files)} engine files + {len(extra_files)} core files "
        f"+ {len(ui_lot6_files)} UI Lot 6 files + {audited_ui_agnostic} UI agnostic files "
        f"+ {audited_echo_frontend} sovereign UI Apache 2.0 files "
        f"+ {audited_events_status} EchoEvents status files "
        f"+ V7 AST guards (layers={audited_v7_layers}, encap={audited_v7_priv}, "
        f"loc={audited_v7_loc}, defaults={audited_v7_defaults}, doc_parity={audited_v7_doc_parity}, "
        f"zero_owui={audited_v7_zero_owui})."
    )
    if errors:
        print("AUDIT_FAIL:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("AUDIT_KISS_SSOT_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
