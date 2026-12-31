# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Audit KISS/SSOT
author: Wilfried BARNAVON
version: 7.0.0.1
description: Audit AST deterministe KISS/SSOT et gardes frontiere Apache 2.0 (Lots 1..5).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-04 — Inclusion de 14-owui-libs/echo_net_safety.py et 14-owui-libs/echo_http.py dans extra_files.
# 6.69.7.1: Garde LEGACY_CLIENT_FILE_PRESENT, interdiction import echo_gemini_client sur all_files et retrait smoke import legacy.
# 6.69.6.1: Pass #10 interdisant les appels legacy .status() sur EchoEvents hors echo_events.py.
# 6.68.22.1: Ajout de la Pass #9 (audit_echo_frontend_apache2_boundary) verrouillant SPDX Apache 2.0 et zéro import hors echo/ sur 75 fichiers souverains Frontend.
# 6.68.21.1: Ajout de la Pass #8 (audit_echo_backend_orm_boundary) interdisant open_webui.models/internal.db/config et sqlalchemy dans echo/.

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
        webui_src / "lib" / "utils" / "remoteKeyboard.test.ts",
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
    return scanned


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
        LIBS_DIR / "echo_crypto.py",
        LIBS_DIR / "echo_db_schema.py",
        LIBS_DIR / "echo_host_store.py",
        LIBS_DIR / "echo_net_safety.py",
        LIBS_DIR / "echo_http.py",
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
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "models_admin.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "llm_auth.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "cognition.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "codex.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "meta_artifacts.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "wm.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "channels_service.py",
        ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "storage.py",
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
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "models_admin.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "llm_auth.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "cognition.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "codex.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "meta_artifacts.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "wm.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "channels_service.py").resolve(),
        (ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "storage.py").resolve(),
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
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "admin" / "Settings.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "LlmAuth.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "registry.ts",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "EngineCard.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "SecretFieldsAuth.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "PkceSshAuth.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "llm_auth" / "EngineQuotaPanel.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "Settings" / "Audio.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "SettingsModal.svelte",
        ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "chat" / "ModelSelector.svelte",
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

    # 8. Garde frontière Apache 2.0 Lot 4 : zéro import ORM/models/internal.db/config dans open_webui/echo/
    audit_echo_backend_orm_boundary(ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo", errors)

    # 9. Garde frontière Apache 2.0 Lot 5 : SPDX + zéro import composant hôte OWUI dans Zone A UI
    audited_echo_frontend = audit_echo_frontend_apache2_boundary(
        ROOT / "16-docker-echo-webui" / "src", errors
    )

    # 10. Garde protocole EchoEvents : zéro appel legacy .status() hors echo_events.py
    audited_events_status = audit_no_legacy_events_status(ROOT, errors)

    print(
        f"Audited {len(engine_files)} engine files + {len(extra_files)} core files "
        f"+ {len(ui_lot6_files)} UI Lot 6 files + {audited_ui_agnostic} UI agnostic files "
        f"+ {audited_echo_frontend} sovereign UI Apache 2.0 files "
        f"+ {audited_events_status} EchoEvents status files."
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
