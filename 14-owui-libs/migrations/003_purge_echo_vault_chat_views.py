# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 003 - Purge des onglets echo-vault de chat_view_state
author: Wilfried BARNAVON
version: 6.26.12.1
description: Retire les onglets echo-vault persistés dans webui.db::chat_view_state suite au déplacement du Coffre vers /workspace/vault.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.26.12.1: Création de la migration idempotente purgeant les onglets echo-vault de webui.db::chat_view_state.

import copy
import json
import os
import sqlite3
import time
from typing import Any, Optional


def _remove_layout_group(node: Any, group_id: str) -> Any:
    """Élague récursivement la feuille `group_id` de l'arbre `layout`."""
    if not isinstance(node, dict):
        return node
    node_type = node.get("type")
    if node_type == "group":
        return None if node.get("groupId") == group_id else node
    if node_type == "split":
        first = _remove_layout_group(node.get("first"), group_id)
        second = _remove_layout_group(node.get("second"), group_id)
        if first is None:
            return second
        if second is None:
            return first
        updated = dict(node)
        updated["first"] = first
        updated["second"] = second
        return updated
    return node


def _pick_group_active_id(
    raw_tab_ids: list[str],
    old_active_id: str,
    g_tab_ids: list[str],
    new_history: list[str],
    removed_ids: set[str],
) -> str:
    """Sélectionne l'onglet actif d'un groupe après retrait d'onglets."""
    if not g_tab_ids:
        return ""
    g_tab_set = set(g_tab_ids)
    if old_active_id not in removed_ids and old_active_id in g_tab_set:
        return old_active_id
    for tid in reversed(new_history):
        if tid in g_tab_set:
            return tid
    old_idx = (
        raw_tab_ids.index(old_active_id)
        if old_active_id in raw_tab_ids
        else 0
    )
    target_idx = min(max(0, old_idx - 1), len(g_tab_ids) - 1)
    return g_tab_ids[target_idx]


def _strip_echo_vault_from_panels(
    panels: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Purge les onglets `echo-vault` en gardant les invariants PanelTabs."""
    tabs = panels.get("tabs")
    groups = panels.get("groups")
    if not isinstance(tabs, list) or not isinstance(groups, list):
        return panels, False

    removed_ids = {
        t["id"]
        for t in tabs
        if isinstance(t, dict) and t.get("kind") == "echo-vault" and "id" in t
    }
    if not removed_ids:
        return panels, False

    new_tabs = [
        dict(t)
        for t in tabs
        if not (isinstance(t, dict) and t.get("id") in removed_ids)
    ]
    raw_history = panels.get("history")
    new_history = [
        h
        for h in (raw_history if isinstance(raw_history, list) else [])
        if h not in removed_ids
    ]

    updated_groups: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        raw_tab_ids = group.get("tabIds")
        if not isinstance(raw_tab_ids, list):
            raw_tab_ids = []
        g_tab_ids = [tid for tid in raw_tab_ids if tid not in removed_ids]
        old_active_id = group.get("activeId") or ""
        new_group_active = _pick_group_active_id(
            raw_tab_ids, old_active_id, g_tab_ids, new_history, removed_ids
        )
        new_group = dict(group)
        new_group["tabIds"] = g_tab_ids
        new_group["activeId"] = new_group_active
        updated_groups.append(new_group)

    new_layout = copy.deepcopy(panels.get("layout"))
    remaining_groups = list(updated_groups)
    if len(remaining_groups) > 1:
        active_gid = panels.get("activeGroupId")
        kept: list[dict[str, Any]] = []
        removed_gids: list[str] = []
        if any(g["tabIds"] for g in remaining_groups):
            for grp in remaining_groups:
                if grp["tabIds"]:
                    kept.append(grp)
                else:
                    removed_gids.append(grp["id"])
        else:
            keep_gid = (
                active_gid
                if any(g.get("id") == active_gid for g in remaining_groups)
                else remaining_groups[0].get("id")
            )
            kept_one = False
            for grp in remaining_groups:
                if not kept_one and grp.get("id") == keep_gid:
                    kept.append(grp)
                    kept_one = True
                else:
                    removed_gids.append(grp["id"])
        remaining_groups = kept
        for gid in removed_gids:
            if new_layout is not None:
                new_layout = _remove_layout_group(new_layout, gid)

    active_group_id = panels.get("activeGroupId", "")
    remaining_ids = {g["id"] for g in remaining_groups if "id" in g}
    if active_group_id not in remaining_ids and remaining_groups:
        active_group_id = remaining_groups[0].get("id", "")

    active_group = next(
        (g for g in remaining_groups if g.get("id") == active_group_id),
        None,
    )
    new_active_id = (
        active_group.get("activeId", "") if active_group is not None else ""
    )

    new_panels = dict(panels)
    new_panels["tabs"] = new_tabs
    new_panels["history"] = new_history
    new_panels["groups"] = remaining_groups
    new_panels["activeGroupId"] = active_group_id
    new_panels["activeId"] = new_active_id
    new_panels["layout"] = new_layout
    return new_panels, True


def run(dry_run: bool = True) -> dict[str, Any]:
    """Purge les onglets `echo-vault` de webui.db::chat_view_state."""
    data_dir = (
        os.environ.get("ECHO_DATA_DIR")
        or os.environ.get("DATA_DIR")
        or "/app/backend/data"
    )
    webui_db_path = os.path.join(data_dir, "webui.db")

    if (
        not os.path.isfile(webui_db_path)
        or os.path.getsize(webui_db_path) == 0
    ):
        return {
            "dry_run": bool(dry_run),
            "scanned": 0,
            "matched": 0,
            "updated": 0,
        }

    scanned = 0
    matched = 0
    updated = 0
    conn: Optional[sqlite3.Connection] = None

    try:
        conn = sqlite3.connect(webui_db_path, timeout=15.0)
        conn.execute("PRAGMA busy_timeout=15000")
        row = conn.execute("PRAGMA quick_check(1)").fetchone()
        if not row or row[0] != "ok":
            raise RuntimeError(
                f"Intégrité SQLite invalide sur {webui_db_path}: {row}"
            )

        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type='table' AND name='chat_view_state'"
        ).fetchone()
        if not has_table:
            return {
                "dry_run": bool(dry_run),
                "scanned": 0,
                "matched": 0,
                "updated": 0,
            }

        rows = conn.execute(
            "SELECT user_id, chat_id, state FROM chat_view_state "
            "WHERE state LIKE '%echo-vault%'"
        ).fetchall()

        now_ts = int(time.time())
        pending_updates: list[tuple[str, int, Any, Any]] = []

        for user_id, chat_id, raw_state in rows:
            scanned += 1
            if isinstance(raw_state, str):
                try:
                    data = json.loads(raw_state)
                except json.JSONDecodeError:
                    continue
            elif isinstance(raw_state, dict):
                data = dict(raw_state)
            else:
                continue

            if not isinstance(data, dict):
                continue
            panels = data.get("panels")
            if not isinstance(panels, dict):
                continue

            new_panels, changed = _strip_echo_vault_from_panels(panels)
            if not changed:
                continue

            matched += 1
            if not dry_run:
                new_state = dict(data)
                new_state["panels"] = new_panels
                pending_updates.append(
                    (
                        json.dumps(new_state, ensure_ascii=False),
                        now_ts,
                        user_id,
                        chat_id,
                    )
                )

        if not dry_run and pending_updates:
            conn.executemany(
                "UPDATE chat_view_state SET state = ?, updated_at = ? "
                "WHERE user_id = ? AND chat_id = ?",
                pending_updates,
            )
            conn.commit()
            updated = len(pending_updates)
    finally:
        if conn is not None:
            conn.close()

    return {
        "dry_run": bool(dry_run),
        "scanned": scanned,
        "matched": matched,
        "updated": updated,
    }
