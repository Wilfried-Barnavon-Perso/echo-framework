# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Tasks Engine
author: Wilfried BARNAVON
version: 6.68.21.1
description: Moteur SSOT unifié de gestion des tâches de plan et checklists UI.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.21.1: Retrait de sio_proxy et diffusion souveraine des tâches via EchoWindowManager.broadcast_chat_tasks().
# 6.68.20.1: Découplage total de open_webui.* via echo_host_store (HostChats, is_saved_chat_id, sio_proxy) au niveau module.
# 6.40.1.2: Suppression de parent_id et déduction systématique de la hiérarchie depuis id (_infer_parent_id, add_tasks_to_tree par id).
# 6.40.1.1: Création du moteur SSOT unifié des tâches de plan et checklists UI (arbre n-aire, rollup/cascade, Markdown bidirectionnel, projection chat.tasks + Socket.IO).

import asyncio
from contextlib import closing
import inspect
import json
import os
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from echo_codex_git import CodexRepo
from echo_constants import (
    CODEX_WORKSPACE_PLANS,
    ECHO_BASE_DATA_DIR,
    ECHO_STANDALONE_TASKS_SETTING_KEY,
    ECHO_TASK_STATUS_ALIASES,
    ECHO_TASK_STATUS_MARKERS,
    ECHO_TASK_TERMINAL_STATUSES,
    ECHO_USERS_ROOT,
)
from echo_paths import get_codex_lock
from echo_state_manager import EchoStateManager

try:
    from echo_host_store import (
        HostChats as Chats,
        is_saved_chat_id,
    )
except ImportError:
    Chats = None  # type: ignore
    is_saved_chat_id = None  # type: ignore

try:
    from echo_window_manager import get_window_manager
except ImportError:
    get_window_manager = None  # type: ignore

_MD_TASK_LINE_RE = re.compile(r"^([ \t]*)[-*]\s+\[([ /xX!-])\]\s+(.*)$")
_MD_BACKTICK_ID_RE = re.compile(r"^`(\d+(?:\.\d+)*)`\s+(.+)$")
_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---(?:\r?\n|$)", re.DOTALL)
_FM_STATUS_RE = re.compile(r"^status:\s*['\"]?([a-zA-Z0-9_-]+)['\"]?\s*$", re.MULTILINE)
_FM_GOAL_RE = re.compile(r"^goal:\s*['\"]?(.*?)['\"]?\s*$", re.MULTILINE)

_MD_MARKER_TO_STATUS = {
    " ": "pending",
    "/": "in_progress",
    "x": "completed",
    "X": "completed",
    "!": "failed",
    "-": "cancelled",
}

_CONTENT_ALIASES = ("content", "title", "label", "text", "name", "description")


# ==============================================================================
# 1. NORMALISATION & ARBRE N-AIRE PUR
# ==============================================================================

def _extract_dict(raw_item: Any) -> Optional[Dict[str, Any]]:
    """Convertit un BaseModel, dict ou str en dictionnaire brut exploitable."""
    if hasattr(raw_item, "model_dump"):
        return dict(raw_item.model_dump(exclude_none=True))
    if isinstance(raw_item, dict):
        return dict(raw_item)
    if isinstance(raw_item, str):
        text = raw_item.strip()
        return {"content": text} if text else None
    return None


def _extract_content(data: Dict[str, Any]) -> str:
    """Extrait le libellé d'une tâche en tolérant les alias courants."""
    for key in _CONTENT_ALIASES:
        val = data.get(key)
        if val is not None:
            cleaned = str(val).strip()
            if cleaned:
                return cleaned
    return ""


def normalize_task_status(raw: Any, default: str = "pending", strict: bool = False) -> str:
    """Normalise un statut de tâche via ECHO_TASK_STATUS_ALIASES."""
    if raw is None:
        if strict:
            raise ValueError("Statut de tâche manquant.")
        return default
    key = str(raw).strip().lower()
    if not key:
        if strict:
            raise ValueError("Statut de tâche vide.")
        return default
    resolved = ECHO_TASK_STATUS_ALIASES.get(key)
    if resolved is None:
        if strict:
            raise ValueError(f"Statut de tâche invalide : '{raw}'.")
        return default
    return resolved


def _compute_container_status(statuses: List[str]) -> str:
    """Calcule le statut agrégé d'un conteneur à partir des statuts de ses enfants directs."""
    if "in_progress" in statuses:
        return "in_progress"
    if "failed" in statuses:
        return "failed"
    if all(s == "cancelled" for s in statuses):
        return "cancelled"
    if all(s in ("completed", "cancelled") for s in statuses) and any(
        s == "completed" for s in statuses
    ):
        return "completed"
    if any(s in ("completed", "cancelled") for s in statuses) and any(
        s == "pending" for s in statuses
    ):
        return "in_progress"
    return "pending"


def _infer_parent_id(task_id: str) -> Optional[str]:
    """Déduit l'identifiant du parent direct à partir d'un ID hiérarchique (ex: '1.2.1' -> '1.2')."""
    tid = str(task_id or "").strip()
    if "." not in tid:
        return None
    parent = tid.rsplit(".", 1)[0].strip()
    return parent or None


def recompute_tree_state(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Recalcule profondeur, conteneurs, statuts agrégés et compteurs de feuilles."""
    result: List[Dict[str, Any]] = []
    by_id: Dict[str, Dict[str, Any]] = {}
    children_map: Dict[str, List[Dict[str, Any]]] = {}

    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        tid = str(raw.get("id") or "").strip()
        if not tid:
            continue
        node = {
            "id": tid,
            "depth": 0,
            "content": str(raw.get("content") or "").strip(),
            "status": normalize_task_status(raw.get("status"), default="pending"),
            "is_container": False,
            "leaves_done": 0,
            "leaves_total": 0,
        }
        result.append(node)
        by_id[tid] = node

    for node in result:
        tid = node["id"]
        pid = _infer_parent_id(tid)
        if pid is not None and pid in by_id and pid != tid:
            children_map.setdefault(pid, []).append(node)

    for node in result:
        tid = node["id"]
        depth = 0
        seen: Set[str] = {tid}
        cur_pid = _infer_parent_id(tid)
        while cur_pid is not None and cur_pid in by_id and cur_pid not in seen:
            seen.add(cur_pid)
            depth += 1
            cur_pid = _infer_parent_id(cur_pid)
        if depth == 0 and "." in tid:
            # Conserve un repli cohérent si un ID hiérarchique orphelin est fourni sans parent
            depth = tid.count(".") if tid.split(".")[0].isdigit() else 0
        node["depth"] = depth
        node["is_container"] = len(children_map.get(tid, [])) > 0

    for node in sorted(result, key=lambda n: n["depth"], reverse=True):
        kids = children_map.get(node["id"], [])
        if not kids:
            node["is_container"] = False
            node["leaves_done"] = 0
            node["leaves_total"] = 0
            continue
        node["is_container"] = True
        node["status"] = _compute_container_status([k["status"] for k in kids])
        done = 0
        total = 0
        for kid in kids:
            if kid["is_container"]:
                done += kid["leaves_done"]
                total += kid["leaves_total"]
            else:
                total += 1
                if kid["status"] == "completed":
                    done += 1
        node["leaves_done"] = done
        node["leaves_total"] = total

    return result


def normalize_input_tasks(raw_tasks: List[Any]) -> List[Dict[str, Any]]:
    """Normalise des tâches hétérogènes en arbre plat pré-ordre à IDs canoniques."""
    parsed_entries: List[Dict[str, Any]] = []
    first_idx_by_orig_id: Dict[str, int] = {}

    for raw in raw_tasks or []:
        data = _extract_dict(raw)
        if not data:
            continue
        content = _extract_content(data)
        if not content:
            continue
        raw_id = data.get("id")
        orig_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
        idx = len(parsed_entries)
        parsed_entries.append({
            "idx": idx,
            "orig_id": orig_id,
            "content": content,
            "status": normalize_task_status(data.get("status"), default="pending"),
        })
        if orig_id is not None and orig_id not in first_idx_by_orig_id:
            first_idx_by_orig_id[orig_id] = idx

    children_by_idx: Dict[Optional[int], List[int]] = {}
    for entry in parsed_entries:
        p_idx: Optional[int] = None
        if entry["orig_id"] is not None:
            inferred_pid = _infer_parent_id(entry["orig_id"])
            if inferred_pid is not None and inferred_pid in first_idx_by_orig_id:
                candidate_p = first_idx_by_orig_id[inferred_pid]
                if candidate_p != entry["idx"]:
                    p_idx = candidate_p
        children_by_idx.setdefault(p_idx, []).append(entry["idx"])

    ordered: List[Dict[str, Any]] = []
    used_ids: Set[str] = set()
    visited: Set[int] = set()

    def _visit(entry_idx: int, parent_final_id: Optional[str], sibling_num: int) -> int:
        if entry_idx in visited:
            return sibling_num
        visited.add(entry_idx)
        entry = parsed_entries[entry_idx]
        orig_id = entry["orig_id"]
        if orig_id is not None and orig_id not in used_ids:
            final_id = orig_id
        else:
            prefix = f"{parent_final_id}." if parent_final_id is not None else ""
            k = sibling_num
            while f"{prefix}{k}" in used_ids:
                k += 1
            final_id = f"{prefix}{k}"
            sibling_num = k
        used_ids.add(final_id)
        ordered.append({
            "id": final_id,
            "content": entry["content"],
            "status": entry["status"],
        })
        child_counter = 1
        for c_idx in children_by_idx.get(entry_idx, []):
            child_counter = _visit(c_idx, final_id, child_counter) + 1
        return sibling_num

    root_counter = 1
    for r_idx in children_by_idx.get(None, []):
        root_counter = _visit(r_idx, None, root_counter) + 1

    # Filet anti-cycle : rattache à la racine d'éventuels nœuds isolés dans un cycle
    for entry in parsed_entries:
        if entry["idx"] not in visited:
            root_counter = _visit(entry["idx"], None, root_counter) + 1

    return recompute_tree_state(ordered)


def parse_tasks_markdown(md_text: str) -> List[Dict[str, Any]]:
    """Parse une checklist Markdown indentée en arbre plat pré-ordre à IDs canoniques."""
    if not md_text:
        return []

    stack: List[Tuple[int, str]] = []
    child_counters: Dict[Optional[str], int] = {}
    items: List[Dict[str, Any]] = []

    for line in md_text.splitlines():
        match = _MD_TASK_LINE_RE.match(line)
        if not match:
            continue
        indent_raw, marker_char, body = match.groups()
        content = body.strip()
        if not content:
            continue
        id_match = _MD_BACKTICK_ID_RE.match(content)
        if id_match:
            content = id_match.group(2).strip()
        if not content:
            continue

        indent = len(indent_raw.replace("\t", "    "))
        while stack and stack[-1][0] >= indent:
            stack.pop()

        parent_id = stack[-1][1] if stack else None
        next_num = child_counters.get(parent_id, 0) + 1
        child_counters[parent_id] = next_num
        node_id = f"{parent_id}.{next_num}" if parent_id is not None else str(next_num)

        items.append({
            "id": node_id,
            "content": content,
            "status": _MD_MARKER_TO_STATUS.get(marker_char, "pending"),
        })
        stack.append((indent, node_id))

    return recompute_tree_state(items)


def render_tasks_markdown(items: List[Dict[str, Any]]) -> str:
    """Sérialise une liste plate de tâches en checklist Markdown indentée."""
    if not items:
        return "- [ ] `1` Aucune tâche.\n"

    lines: List[str] = []
    for item in items:
        depth = max(0, int(item.get("depth", 0)))
        status = normalize_task_status(item.get("status"), default="pending")
        marker = ECHO_TASK_STATUS_MARKERS[status]
        tid = str(item.get("id") or "").strip()
        content = str(item.get("content") or "").strip()
        indent = "  " * depth
        lines.append(f"{indent}- {marker} `{tid}` {content}")
    return "\n".join(lines) + "\n"


def _collect_descendants(children_map: Dict[str, List[Dict[str, Any]]], root_id: str) -> List[Dict[str, Any]]:
    """Collecte tous les descendants d'un nœud dans l'arbre."""
    descendants: List[Dict[str, Any]] = []
    queue = list(children_map.get(root_id, []))
    seen: Set[str] = {root_id}
    while queue:
        cur = queue.pop(0)
        cid = cur["id"]
        if cid in seen:
            continue
        seen.add(cid)
        descendants.append(cur)
        queue.extend(children_map.get(cid, []))
    return descendants


def apply_task_updates(
    items: List[Dict[str, Any]],
    updates: List[Any],
) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Applique des mises à jour de statut/libellé avec cascade descendante et recalcul."""
    working = recompute_tree_state(items)
    by_id: Dict[str, Dict[str, Any]] = {node["id"]: node for node in working}
    children_map: Dict[str, List[Dict[str, Any]]] = {}
    for node in working:
        pid = _infer_parent_id(node["id"])
        if pid is not None and pid in by_id and pid != node["id"]:
            children_map.setdefault(pid, []).append(node)

    changes_log: List[str] = []
    not_found_ids: List[str] = []

    for raw_upd in updates or []:
        data = _extract_dict(raw_upd)
        if not data:
            continue
        tid = str(data.get("id") or "").strip()
        if not tid or tid not in by_id:
            if tid:
                not_found_ids.append(tid)
            continue

        target = by_id[tid]
        new_content = data.get("content")
        if new_content is not None and str(new_content).strip():
            cleaned_content = str(new_content).strip()
            if cleaned_content != target["content"]:
                target["content"] = cleaned_content
                changes_log.append(f"{tid}: libellé mis à jour")

        raw_status = data.get("status")
        if raw_status is not None and str(raw_status).strip():
            new_status = normalize_task_status(raw_status, strict=True)
            old_status = target["status"]
            target["status"] = new_status
            if new_status != old_status:
                changes_log.append(f"{tid}: {old_status} -> {new_status}")

            if target["is_container"] and new_status in ECHO_TASK_TERMINAL_STATUSES:
                for desc in _collect_descendants(children_map, tid):
                    if desc["status"] in ("pending", "in_progress"):
                        old_d = desc["status"]
                        desc["status"] = new_status
                        changes_log.append(
                            f"{desc['id']}: {old_d} -> {new_status} (cascade depuis {tid})"
                        )

    return recompute_tree_state(working), changes_log, not_found_ids


def add_tasks_to_tree(
    items: List[Dict[str, Any]],
    new_tasks: List[Any],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Ajoute des tâches à la racine ou sous un parent déduit de l'ID en pré-ordre."""
    working = [dict(it) for it in (items or [])]
    added_ids: List[str] = []

    for raw in new_tasks or []:
        data = _extract_dict(raw)
        if not data:
            continue
        content = _extract_content(data)
        if not content:
            continue
        status = normalize_task_status(data.get("status"), default="pending")
        raw_id = data.get("id")
        orig_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

        existing_ids = {str(t["id"]) for t in working}
        inferred_pid: Optional[str] = None
        if orig_id is None:
            k = len([t for t in working if _infer_parent_id(str(t["id"])) is None]) + 1
            while str(k) in existing_ids:
                k += 1
            new_id = str(k)
        else:
            inferred_pid = _infer_parent_id(orig_id)
            if inferred_pid is not None:
                if inferred_pid not in existing_ids:
                    raise ValueError(f"Tâche parente introuvable : '{inferred_pid}'.")
                if orig_id not in existing_ids:
                    new_id = orig_id
                else:
                    k = len(
                        [t for t in working if _infer_parent_id(str(t["id"])) == inferred_pid]
                    ) + 1
                    while f"{inferred_pid}.{k}" in existing_ids:
                        k += 1
                    new_id = f"{inferred_pid}.{k}"
            else:
                if orig_id not in existing_ids:
                    new_id = orig_id
                else:
                    k = len([t for t in working if _infer_parent_id(str(t["id"])) is None]) + 1
                    while str(k) in existing_ids:
                        k += 1
                    new_id = str(k)

        new_node = {
            "id": new_id,
            "depth": 0,
            "content": content,
            "status": status,
            "is_container": False,
            "leaves_done": 0,
            "leaves_total": 0,
        }

        if inferred_pid is None:
            working.append(new_node)
        else:
            p_idx = next(i for i, t in enumerate(working) if str(t["id"]) == inferred_pid)
            insert_idx = p_idx + 1
            prefix_dot = f"{inferred_pid}."
            for idx in range(p_idx + 1, len(working)):
                cur_id = str(working[idx]["id"])
                if cur_id == inferred_pid or cur_id.startswith(prefix_dot):
                    insert_idx = idx + 1
                else:
                    break
            working.insert(insert_idx, new_node)

        added_ids.append(new_id)

    return recompute_tree_state(working), added_ids


def remove_tasks_from_tree(
    items: List[Dict[str, Any]],
    task_ids: List[str],
) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Supprime les tâches ciblées ainsi que tous leurs descendants."""
    working = [dict(it) for it in (items or [])]
    existing_ids = {str(t["id"]) for t in working}
    children_map: Dict[str, List[Dict[str, Any]]] = {}
    for t in working:
        tid = str(t["id"])
        pid = _infer_parent_id(tid)
        if pid is not None and pid in existing_ids and pid != tid:
            children_map.setdefault(pid, []).append(t)

    to_remove: Set[str] = set()
    not_found_ids: List[str] = []

    for raw_id in task_ids or []:
        tid = str(raw_id or "").strip()
        if not tid:
            continue
        if tid not in existing_ids:
            not_found_ids.append(tid)
            continue
        to_remove.add(tid)
        for desc in _collect_descendants(children_map, tid):
            to_remove.add(str(desc["id"]))

    removed_ids = [str(t["id"]) for t in working if str(t["id"]) in to_remove]
    remaining = [t for t in working if str(t["id"]) not in to_remove]
    return recompute_tree_state(remaining), removed_ids, not_found_ids


def summarize_tasks(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Calcule les statistiques exclusivement sur les tâches feuilles."""
    leaves = [t for t in (items or []) if not t.get("is_container")]
    counts = {
        "pending": 0,
        "in_progress": 0,
        "completed": 0,
        "failed": 0,
        "cancelled": 0,
    }
    next_pending: Optional[Dict[str, str]] = None

    for leaf in leaves:
        status = normalize_task_status(leaf.get("status"), default="pending")
        counts[status] += 1
        if status == "pending" and next_pending is None:
            next_pending = {
                "id": str(leaf.get("id") or ""),
                "content": str(leaf.get("content") or ""),
            }

    leaves_total = len(leaves)
    has_active = (counts["pending"] + counts["in_progress"] + counts["failed"]) > 0
    all_terminal = leaves_total > 0 and not has_active

    return {
        "leaves_total": leaves_total,
        "total_nodes": len(items or []),
        "pending": counts["pending"],
        "in_progress": counts["in_progress"],
        "completed": counts["completed"],
        "failed": counts["failed"],
        "cancelled": counts["cancelled"],
        "has_active": has_active,
        "all_terminal": all_terminal,
        "next_pending": next_pending,
    }


def format_tasks_for_llm(
    items: List[Dict[str, Any]],
    plan_meta: Optional[Dict[str, Any]] = None,
) -> str:
    """Formate l'état complet des tâches et leur synthèse pour le contexte LLM."""
    stats = summarize_tasks(items)
    lines: List[str] = []
    if plan_meta:
        pid = plan_meta.get("plan_id") or ""
        title = plan_meta.get("plan_title") or pid
        status = plan_meta.get("status") or ""
        lines.append(f"### Tâches du plan `{pid}` — {title} (`{status}`)")
    else:
        lines.append("### Checklist des tâches de la session")

    lines.append(
        f"Progression feuilles : {stats['completed']}/{stats['leaves_total']} terminées "
        f"(en cours : {stats['in_progress']}, en attente : {stats['pending']}, "
        f"échouées : {stats['failed']}, annulées : {stats['cancelled']})."
    )
    if stats["next_pending"]:
        nxt = stats["next_pending"]
        lines.append(f"Prochaine feuille en attente : `{nxt['id']}` {nxt['content']}")
    lines.append("")
    lines.append(render_tasks_markdown(items).rstrip())
    return "\n".join(lines)


def format_tasks_for_compaction(
    items: List[Dict[str, Any]],
    plan_meta: Optional[Dict[str, Any]] = None,
) -> str:
    """Formate un résumé compact (<= 40 lignes) des tâches pour la compaction contextuelle."""
    if not items:
        return ""
    stats = summarize_tasks(items)
    if plan_meta:
        header = (
            f"[PLAN ACTIF `{plan_meta.get('plan_id', '')}` "
            f"({plan_meta.get('status', 'executing')})] "
            f"{plan_meta.get('plan_title', '')}".strip()
        )
    else:
        header = "[CHECKLIST SESSION]"

    summary = (
        f"Avancement : {stats['completed']}/{stats['leaves_total']} feuilles terminées | "
        f"en cours={stats['in_progress']} | attente={stats['pending']} | "
        f"échouées={stats['failed']} | annulées={stats['cancelled']}"
    )
    lines = [header, summary]
    if stats["next_pending"]:
        nxt = stats["next_pending"]
        lines.append(f"Prochaine tâche : `{nxt['id']}` {nxt['content'][:120]}")

    rendered = render_tasks_markdown(items).splitlines()
    max_body_lines = 40 - len(lines)
    if len(rendered) <= max_body_lines:
        lines.extend(rendered)
    else:
        keep = max(1, max_body_lines - 1)
        lines.extend(rendered[:keep])
        lines.append(f"... ({len(rendered) - keep} ligne(s) supplémentaire(s) omise(s))")
    return "\n".join(lines[:40])


# ==============================================================================
# 2. PERSISTANCE (PLANS CODEX & TÂCHES STANDALONE)
# ==============================================================================

def _extract_plan_frontmatter_info(plan_content: str) -> Tuple[Optional[str], Optional[str]]:
    """Extrait (status, goal) depuis le frontmatter YAML d'un fichier de plan."""
    if not plan_content:
        return None, None
    fm_match = _FRONTMATTER_RE.match(plan_content)
    block = fm_match.group(1) if fm_match else plan_content
    st_match = _FM_STATUS_RE.search(block)
    goal_match = _FM_GOAL_RE.search(block)
    status = st_match.group(1).strip().lower() if st_match else None
    goal = goal_match.group(1).strip() if goal_match else None
    return status, goal


def _tasks_filename_for(plan_file: str) -> str:
    """Construit le nom du fichier tasks_<plan_file> en préservant un éventuel sous-dossier."""
    norm = plan_file.replace("\\", "/").strip("/")
    dirname, base = os.path.split(norm)
    t_base = base if base.startswith("tasks_") else f"tasks_{base}"
    return f"{dirname}/{t_base}" if dirname else t_base


def resolve_plan_files(user_id: str, chat_id: str, plan_id: str) -> Optional[Dict[str, str]]:
    """Résout les chemins et métadonnées d'un plan via echo_resources et CodexRepo."""
    clean_plan_id = str(plan_id or "").strip()
    if not clean_plan_id:
        return None

    state = EchoStateManager(user_id=user_id, chat_id=chat_id)
    res = state.get_resource(clean_plan_id)

    plan_file: Optional[str] = None
    if res and res.get("storage_path"):
        sp = str(res["storage_path"]).replace("\\", "/").strip("/")
        prefix = f"codex/{CODEX_WORKSPACE_PLANS}/"
        plan_file = sp[len(prefix):] if sp.startswith(prefix) else os.path.basename(sp)

    repo = CodexRepo(user_id, chat_id, CODEX_WORKSPACE_PLANS)
    if not plan_file:
        for f_dict in repo.list_files():
            fname = str(f_dict.get("filename") or "")
            if fname.startswith(f"{clean_plan_id}_") and fname.endswith(".md"):
                plan_file = fname
                break

    if not plan_file:
        return None

    plan_data = repo.read_file(plan_file)
    if not res and not plan_data:
        return None

    fm_status, fm_goal = _extract_plan_frontmatter_info(
        plan_data.get("content", "") if isinstance(plan_data, dict) else ""
    )
    status = fm_status or (res.get("status") if res else None) or "proposed"
    plan_title = (
        (res.get("name") if res else None)
        or (res.get("plan_goal") if res else None)
        or fm_goal
        or clean_plan_id
    )
    return {
        "plan_id": clean_plan_id,
        "plan_file": plan_file,
        "tasks_file": _tasks_filename_for(plan_file),
        "plan_title": str(plan_title),
        "status": str(status),
    }


def find_executing_plan(user_id: str, chat_id: str) -> Optional[Dict[str, str]]:
    """Retourne le plan au statut executing le plus récent de la session, ou None."""
    state = EchoStateManager(user_id=user_id, chat_id=chat_id)
    plans = state.get_resources(resource_type="plan", status="executing")
    if not plans:
        return None

    latest = max(plans, key=lambda r: float(r.get("updated_at") or r.get("created_at") or 0.0))
    plan_id = str(latest.get("id") or "").strip()
    if not plan_id:
        return None

    resolved = resolve_plan_files(user_id, chat_id, plan_id)
    if resolved:
        resolved["status"] = "executing"
        return resolved

    sp = str(latest.get("storage_path") or "").replace("\\", "/").strip("/")
    prefix = f"codex/{CODEX_WORKSPACE_PLANS}/"
    plan_file = sp[len(prefix):] if sp.startswith(prefix) else os.path.basename(sp)
    if not plan_file:
        return None
    return {
        "plan_id": plan_id,
        "plan_file": plan_file,
        "tasks_file": _tasks_filename_for(plan_file),
        "plan_title": str(latest.get("name") or latest.get("plan_goal") or plan_id),
        "status": "executing",
    }


def _load_plan_tasks_sync(user_id: str, chat_id: str, plan_id: str) -> Optional[Dict[str, Any]]:
    """Lit les tâches d'un plan depuis le Codex sans verrou asyncio (usage synchrone interne)."""
    plan_meta = resolve_plan_files(user_id, chat_id, plan_id)
    if not plan_meta:
        return None
    repo = CodexRepo(user_id, chat_id, CODEX_WORKSPACE_PLANS)
    data = repo.read_file(plan_meta["tasks_file"])
    raw_md = data.get("content", "") if isinstance(data, dict) else ""
    return {
        "plan_meta": plan_meta,
        "items": parse_tasks_markdown(raw_md),
        "raw_markdown": raw_md,
    }


async def load_plan_tasks(user_id: str, chat_id: str, plan_id: str) -> Optional[Dict[str, Any]]:
    """Lit et parse le fichier tasks_ d'un plan sous verrou Codex de session."""
    async with get_codex_lock(user_id, chat_id):
        return await asyncio.to_thread(_load_plan_tasks_sync, user_id, chat_id, plan_id)


def _save_plan_tasks_sync(
    user_id: str,
    chat_id: str,
    plan_id: str,
    items: List[Dict[str, Any]],
    commit_msg: Optional[str] = None,
) -> Dict[str, Any]:
    """Sérialise, commit et met à jour echo_resources pour les tâches d'un plan (interne)."""
    plan_meta = resolve_plan_files(user_id, chat_id, plan_id)
    if not plan_meta:
        raise ValueError(f"Plan introuvable : '{plan_id}'.")

    if items and all(isinstance(t, dict) and str(t.get("id") or "").strip() for t in items):
        normalized = recompute_tree_state(items)
    else:
        normalized = normalize_input_tasks(items)

    md_content = render_tasks_markdown(normalized)
    msg = commit_msg or f"Update tasks {plan_id}"
    repo = CodexRepo(user_id, chat_id, CODEX_WORKSPACE_PLANS)
    commit_sha = repo.commit_file(plan_meta["tasks_file"], md_content, msg)

    state = EchoStateManager(user_id=user_id, chat_id=chat_id)
    existing_res = state.get_resource(plan_id) or {}
    state.save_resource(
        id=plan_id,
        name=existing_res.get("name") or plan_meta["plan_title"],
        resource_type="plan",
        status=plan_meta.get("status") or existing_res.get("status") or "proposed",
        mime="text/markdown",
        plan_goal=existing_res.get("plan_goal") or "",
        author_model=existing_res.get("author_model") or "",
        git_tracked=True,
        last_commit=(commit_sha or "")[:12],
        commit_msg=msg,
        storage_path=existing_res.get("storage_path")
        or f"codex/{CODEX_WORKSPACE_PLANS}/{plan_meta['plan_file']}",
    )
    return {
        "plan_meta": plan_meta,
        "items": normalized,
        "raw_markdown": md_content,
        "commit_sha": (commit_sha or "")[:12],
        "tasks_file": plan_meta["tasks_file"],
    }


async def save_plan_tasks(
    user_id: str,
    chat_id: str,
    plan_id: str,
    items: List[Dict[str, Any]],
    commit_msg: Optional[str] = None,
) -> Dict[str, Any]:
    """Commit le fichier tasks_ d'un plan sous verrou Codex et actualise echo_resources."""
    async with get_codex_lock(user_id, chat_id):
        return await asyncio.to_thread(
            _save_plan_tasks_sync, user_id, chat_id, plan_id, items, commit_msg
        )


def load_standalone_tasks(user_id: str, chat_id: str) -> Optional[Dict[str, Any]]:
    """Charge les tâches standalone persistées dans echo_settings (session.db)."""
    state = EchoStateManager(user_id=user_id, chat_id=chat_id)
    raw = state.get_session_setting(ECHO_STANDALONE_TASKS_SETTING_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    raw_items = data.get("items") or []
    items = recompute_tree_state(raw_items) if isinstance(raw_items, list) else []
    return {
        "message_id": data.get("message_id"),
        "updated_at": data.get("updated_at"),
        "items": items,
    }


def save_standalone_tasks(
    user_id: str,
    chat_id: str,
    items: List[Dict[str, Any]],
    message_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Persiste les tâches standalone en JSON dans echo_settings (session.db)."""
    if items and all(isinstance(t, dict) and str(t.get("id") or "").strip() for t in items):
        normalized = recompute_tree_state(items)
    else:
        normalized = normalize_input_tasks(items)
    payload = {
        "message_id": message_id,
        "updated_at": time.time(),
        "items": normalized,
    }
    state = EchoStateManager(user_id=user_id, chat_id=chat_id)
    state.save_session_setting(
        ECHO_STANDALONE_TASKS_SETTING_KEY,
        json.dumps(payload, ensure_ascii=False),
    )
    return payload


def clear_standalone_tasks(user_id: str, chat_id: str) -> bool:
    """Supprime la clé standalone_tasks de echo_settings (session.db)."""
    state = EchoStateManager(user_id=user_id, chat_id=chat_id)
    return state.delete_session_setting(ECHO_STANDALONE_TASKS_SETTING_KEY)


def build_active_tasks_compaction_snapshot(user_id: str, chat_id: str) -> str:
    """Construit un snapshot compact des tâches actives (plan executing ou standalone)."""
    exec_plan = find_executing_plan(user_id, chat_id)
    if exec_plan:
        loaded = _load_plan_tasks_sync(user_id, chat_id, exec_plan["plan_id"])
        if loaded and loaded.get("items"):
            return format_tasks_for_compaction(
                loaded["items"],
                plan_meta=loaded.get("plan_meta") or exec_plan,
            )

    standalone = load_standalone_tasks(user_id, chat_id)
    if standalone and standalone.get("items"):
        return format_tasks_for_compaction(standalone["items"])
    return ""


# ==============================================================================
# 3. PROJECTION UI & SYNCHRONISATION OPEN WEBUI
# ==============================================================================

def build_ui_tasks_payload(
    items: List[Dict[str, Any]],
    plan_meta: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Construit le payload JSON des tâches destiné à l'interface ECHO-UI."""
    normalized = recompute_tree_state(items) if items else []
    payload: List[Dict[str, Any]] = []
    for item in normalized:
        payload.append({
            "id": item["id"],
            "depth": item["depth"],
            "content": item["content"],
            "status": item["status"],
            "is_container": item["is_container"],
            "leaves_done": item["leaves_done"],
            "leaves_total": item["leaves_total"],
        })
    if plan_meta and payload:
        payload[0]["plan_id"] = plan_meta.get("plan_id")
        payload[0]["plan_file"] = plan_meta.get("plan_file")
        payload[0]["plan_title"] = plan_meta.get("plan_title")
    return payload


async def sync_tasks_to_ui(
    chat_id: str,
    items: List[Dict[str, Any]],
    plan_meta: Optional[Dict[str, Any]] = None,
    event_emitter: Any = None,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Persiste la projection des tâches dans OWUI et notifie le frontend (best-effort)."""
    payload = build_ui_tasks_payload(items, plan_meta)

    if chat_id:
        try:
            if Chats is not None and is_saved_chat_id is not None and is_saved_chat_id(chat_id):
                res = Chats.update_chat_tasks_by_id(chat_id, payload)
                if inspect.isawaitable(res):
                    await res
        except Exception:
            pass

    delivered = 0
    if user_id and chat_id and get_window_manager is not None:
        try:
            delivered = await get_window_manager().broadcast_chat_tasks(user_id, chat_id, payload)
        except Exception:
            delivered = 0

    if delivered == 0 and event_emitter is not None:
        event_data = {"type": "chat:message:tasks", "data": {"tasks": payload}}
        try:
            res = event_emitter(event_data)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    return payload


async def clear_ui_tasks_if_plan(
    chat_id: str,
    plan_id: str,
    event_emitter: Any = None,
    user_id: Optional[str] = None,
) -> bool:
    """Efface la checklist UI uniquement si elle est liée au plan_id spécifié."""
    if not chat_id or not plan_id:
        return False

    if Chats is None or is_saved_chat_id is None or not is_saved_chat_id(chat_id):
        return False

    try:
        res = Chats.get_chat_tasks_by_id(chat_id)
        current = await res if inspect.isawaitable(res) else res
    except Exception:
        return False

    if isinstance(current, list) and any(
        isinstance(t, dict) and t.get("plan_id") == plan_id for t in current
    ):
        await sync_tasks_to_ui(chat_id, [], event_emitter=event_emitter, user_id=user_id)
        return True
    return False


def sync_chat_tasks_db_sync(
    chat_id: str,
    payload: List[Dict[str, Any]],
    webui_db_path: Optional[str] = None,
) -> bool:
    """Met à jour de façon synchrone et best-effort la colonne chat.tasks (GC/clone)."""
    if not chat_id:
        return False

    db_path = webui_db_path
    if not db_path:
        if is_saved_chat_id is not None and not is_saved_chat_id(chat_id):
            return False
        if Chats is not None:
            try:
                fn = getattr(Chats, "update_chat_tasks_by_id", None)
                if fn is not None and not inspect.iscoroutinefunction(fn):
                    res = fn(chat_id, payload)
                    if not inspect.isawaitable(res):
                        return True
                sync_fn = getattr(Chats, "update_chat_tasks_by_id_sync", None)
                if sync_fn is not None:
                    return sync_fn(chat_id, payload) is not None
            except Exception:
                pass

        for candidate in (
            os.path.join(ECHO_BASE_DATA_DIR, "webui.db"),
            os.path.join(os.path.dirname(ECHO_USERS_ROOT.rstrip("/\\")), "webui.db"),
        ):
            if os.path.isfile(candidate):
                db_path = candidate
                break

    if not db_path or not os.path.isfile(db_path):
        return False

    try:
        serialized = json.dumps(payload, ensure_ascii=False)
        with closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
            cur = conn.execute(
                "UPDATE chat SET tasks = ? WHERE id = ?",
                (serialized, chat_id),
            )
            conn.commit()
            return cur.rowcount > 0
    except Exception:
        return False


def resync_cloned_ui_tasks_sync(
    user_id: str,
    chat_id: str,
    webui_db_path: Optional[str] = None,
) -> bool:
    """Resynchronise de façon synchrone et best-effort chat.tasks d'un chat cloné/repris."""
    if not user_id or not chat_id:
        return False
    try:
        exec_plan = find_executing_plan(user_id, chat_id)
        if exec_plan:
            loaded = _load_plan_tasks_sync(user_id, chat_id, exec_plan["plan_id"])
            items = loaded.get("items", []) if loaded else []
            meta = loaded.get("plan_meta", exec_plan) if loaded else exec_plan
            payload = build_ui_tasks_payload(items, plan_meta=meta)
        else:
            standalone = load_standalone_tasks(user_id, chat_id)
            items = standalone.get("items", []) if standalone else []
            payload = build_ui_tasks_payload(items)
        return sync_chat_tasks_db_sync(chat_id, payload, webui_db_path=webui_db_path)
    except Exception:
        return False
