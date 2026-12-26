# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires pour le moteur SSOT unifié de tâches (Lot 1 — echo_tasks)."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_core  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_session_clone  # noqa: E402
import echo_session_gc  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_tasks  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _BaseEchoTasksTest(unittest.TestCase):
    """Base de test isolant ECHO_USERS_ROOT et ECHO_BASE_DATA_DIR dans un tempdir."""

    def setUp(self) -> None:
        self._tmpdir_obj = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmpdir_obj.name
        self.users_root = os.path.join(self.tmpdir, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self.user_id = "u_test_1"
        self.chat_id = "c_test_1"
        self._stack = ExitStack()
        for mod in (
            echo_constants,
            echo_paths,
            echo_state_manager,
            echo_codex_git,
            echo_tasks,
            echo_session_clone,
            echo_session_gc,
        ):
            if hasattr(mod, "ECHO_USERS_ROOT"):
                self._stack.enter_context(
                    mock.patch.object(mod, "ECHO_USERS_ROOT", self.users_root)
                )
            if hasattr(mod, "ECHO_BASE_DATA_DIR"):
                self._stack.enter_context(
                    mock.patch.object(mod, "ECHO_BASE_DATA_DIR", self.tmpdir)
                )
        # Réinitialise le cache identity DB vérifié pour ce répertoire temporaire
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()

    def tearDown(self) -> None:
        self._stack.close()
        self._tmpdir_obj.cleanup()

    def _init_session_db(self, chat_id: str | None = None) -> str:
        cid = chat_id or self.chat_id
        db_path = echo_paths.get_echo_db_path(self.user_id, cid)
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_SESSION)
        return db_path

    def _init_webui_db(self, chat_id: str, msg_ids: list[str], tasks_json: str = "[]") -> str:
        webui_db = os.path.join(self.tmpdir, "webui.db")
        with closing(sqlite3.connect(webui_db)) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat (
                    id TEXT PRIMARY KEY,
                    chat TEXT,
                    tasks TEXT
                );
                CREATE TABLE IF NOT EXISTS chat_message (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT,
                    parent_id TEXT,
                    data TEXT
                );
                """
            )
            history_msgs = {
                mid: {"id": mid, "parentId": msg_ids[i - 1] if i > 0 else None}
                for i, mid in enumerate(msg_ids)
            }
            chat_blob = json.dumps({"history": {"messages": history_msgs}})
            conn.execute(
                "INSERT OR REPLACE INTO chat (id, chat, tasks) VALUES (?, ?, ?)",
                (chat_id, chat_blob, tasks_json),
            )
            for i, mid in enumerate(msg_ids):
                conn.execute(
                    "INSERT OR REPLACE INTO chat_message (id, chat_id, parent_id, data) "
                    "VALUES (?, ?, ?, ?)",
                    (f"{chat_id}-{mid}", chat_id, msg_ids[i - 1] if i > 0 else None, "{}"),
                )
            conn.commit()
        return webui_db


class TestEchoTasksTreeAndMarkdown(_BaseEchoTasksTest):
    """Couvre parsing Markdown, rendu, normalisation, rollup, cascade et mutations d'arbre."""

    def test_parse_and_render_mixed_indent_depth5_and_legacy(self) -> None:
        md = (
            "- [ ] `9.9` Niveau 0\n"
            "  - [/] Niveau 1\n"
            "      - [x] Niveau 2 (indent 6)\n"
            "        * [!] Niveau 3 (puce *)\n"
            "          - [-] Niveau 4 (indent 10)\n"
            "\t\t\t- [ ] Niveau 5 (3 tabs = 12)\n"
        )
        items = echo_tasks.parse_tasks_markdown(md)
        self.assertEqual([t["id"] for t in items], ["1", "1.1", "1.1.1", "1.1.1.1", "1.1.1.1.1", "1.1.1.1.1.1"])
        self.assertEqual([t["depth"] for t in items], [0, 1, 2, 3, 4, 5])
        self.assertEqual(items[0]["content"], "Niveau 0")
        self.assertTrue(items[0]["is_container"])
        self.assertFalse(items[-1]["is_container"])

        rendered = echo_tasks.render_tasks_markdown(items)
        reparsed = echo_tasks.parse_tasks_markdown(rendered)
        self.assertEqual([t["id"] for t in reparsed], [t["id"] for t in items])
        self.assertEqual([t["content"] for t in reparsed], [t["content"] for t in items])

        # Tolérance legacy sans IDs backtickés
        legacy_md = "- [ ] Étape A\n  - [x] Sous-étape A1\n  - [ ] Sous-étape A2\n"
        legacy_items = echo_tasks.parse_tasks_markdown(legacy_md)
        self.assertEqual(legacy_items[0]["id"], "1")
        self.assertEqual(legacy_items[0]["status"], "in_progress")
        self.assertEqual(legacy_items[0]["leaves_done"], 1)
        self.assertEqual(legacy_items[0]["leaves_total"], 2)

    def test_recompute_rollup_rules_and_cascade_and_summarize(self) -> None:
        raw = [
            {"id": "1", "content": "Phase 1"},
            {"id": "1.1", "content": "F1", "status": "completed"},
            {"id": "1.2", "content": "F2", "status": "pending"},
            {"id": "2", "content": "Phase 2"},
            {"id": "2.1", "content": "F3", "status": "failed"},
            {"id": "2.2", "content": "F4", "status": "in_progress"},
            {"id": "3", "content": "Phase 3"},
            {"id": "3.1", "content": "F5", "status": "cancelled"},
            {"id": "3.2", "content": "F6", "status": "cancelled"},
        ]
        tree = echo_tasks.normalize_input_tasks(raw)
        for node in tree:
            self.assertNotIn("parent_id", node)
        by_id = {t["id"]: t for t in tree}
        # Mix completed + pending -> in_progress
        self.assertEqual(by_id["1"]["status"], "in_progress")
        self.assertEqual((by_id["1"]["leaves_done"], by_id["1"]["leaves_total"]), (1, 2))
        # in_progress prioritaire sur failed
        self.assertEqual(by_id["2"]["status"], "in_progress")
        # Tous cancelled -> cancelled
        self.assertEqual(by_id["3"]["status"], "cancelled")

        # Cascade descendante sur conteneur -> completed (ne touche pas failed/cancelled)
        updated, log, missing = echo_tasks.apply_task_updates(
            tree,
            [
                {"id": "1", "status": "completed"},
                {"id": "2.2", "status": "completed"},
                {"id": "inexistant", "status": "completed"},
            ],
        )
        self.assertEqual(missing, ["inexistant"])
        self.assertTrue(any("cascade depuis 1" in entry for entry in log))
        u_by_id = {t["id"]: t for t in updated}
        self.assertEqual(u_by_id["1.2"]["status"], "completed")
        self.assertEqual(u_by_id["1"]["status"], "completed")
        # 2.1 failed reste failed -> parent 2 devient failed
        self.assertEqual(u_by_id["2"]["status"], "failed")

        # Vérifions une cascade cancelled sur une branche pending
        tree2 = echo_tasks.normalize_input_tasks([
            {"id": "1", "content": "Groupe"},
            {"id": "1.1", "content": "A", "status": "pending"},
            {"id": "1.2", "content": "B", "status": "in_progress"},
        ])
        updated2, _, _ = echo_tasks.apply_task_updates(tree2, [{"id": "1", "status": "cancelled"}])
        self.assertEqual(
            {t["id"]: t["status"] for t in updated2},
            {"1": "cancelled", "1.1": "cancelled", "1.2": "cancelled"},
        )

        stats = echo_tasks.summarize_tasks(updated)
        # Feuilles : 1.1/1.2/2.2 (completed), 2.1 (failed), 3.1/3.2 (cancelled)
        self.assertEqual(stats["leaves_total"], 6)
        self.assertEqual(stats["total_nodes"], 9)
        self.assertEqual(stats["completed"], 3)
        self.assertEqual(stats["failed"], 1)
        self.assertEqual(stats["cancelled"], 2)
        self.assertTrue(stats["has_active"])
        self.assertFalse(stats["all_terminal"])
        self.assertIsNone(stats["next_pending"])

    def test_hierarchy_inferred_from_id_and_ui_payload_without_parent_id(self) -> None:
        tree = echo_tasks.normalize_input_tasks([
            {"id": "1", "content": "Phase 1"},
            {"id": "1.1", "content": "Sous-phase 1.1"},
            {"id": "1.1.1", "content": "Feuille 1.1.1", "status": "completed"},
        ])
        self.assertEqual([t["depth"] for t in tree], [0, 1, 2])
        self.assertTrue(tree[0]["is_container"])
        self.assertTrue(tree[1]["is_container"])
        self.assertFalse(tree[2]["is_container"])
        self.assertEqual(tree[0]["status"], "completed")
        self.assertEqual((tree[0]["leaves_done"], tree[0]["leaves_total"]), (1, 1))
        for t in tree:
            self.assertNotIn("parent_id", t)

        ui_payload = echo_tasks.build_ui_tasks_payload(tree)
        self.assertEqual([p["depth"] for p in ui_payload], [0, 1, 2])
        for p in ui_payload:
            self.assertNotIn("parent_id", p)

    def test_add_and_remove_tasks_subtree(self) -> None:
        tree = echo_tasks.normalize_input_tasks([
            {"id": "1", "content": "Root 1"},
            {"id": "1.1", "content": "Child 1"},
            {"id": "2", "content": "Root 2"},
        ])
        with self.assertRaises(ValueError):
            echo_tasks.add_tasks_to_tree(tree, [{"id": "999.1", "content": "Orphelin"}])

        tree, added = echo_tasks.add_tasks_to_tree(
            tree,
            [
                {"id": "1.2", "content": "Child 2"},
                {"id": "1.2", "content": "Child 3 (collision)"},
                {"id": "1.1.1", "content": "Grandchild 1", "status": "completed"},
            ],
        )
        self.assertEqual(added, ["1.2", "1.3", "1.1.1"])
        # Pré-ordre vérifié : 1, 1.1, 1.1.1, 1.2, 1.3, 2
        self.assertEqual([t["id"] for t in tree], ["1", "1.1", "1.1.1", "1.2", "1.3", "2"])

        remaining, removed, not_found = echo_tasks.remove_tasks_from_tree(tree, ["1.1", "404"])
        self.assertEqual(removed, ["1.1", "1.1.1"])
        self.assertEqual(not_found, ["404"])
        self.assertEqual([t["id"] for t in remaining], ["1", "1.2", "1.3", "2"])


class TestEchoTasksPersistenceAndIntegrations(_BaseEchoTasksTest):
    """Couvre standalone_tasks, CodexRepo plans, compaction, GC et clone/fork."""

    def test_standalone_tasks_crud(self) -> None:
        self._init_session_db()
        self.assertIsNone(echo_tasks.load_standalone_tasks(self.user_id, self.chat_id))

        items = echo_tasks.normalize_input_tasks(["Lire logs", "Corriger bug"])
        saved = echo_tasks.save_standalone_tasks(
            self.user_id, self.chat_id, items, message_id="msg_st_1"
        )
        self.assertEqual(saved["message_id"], "msg_st_1")

        loaded = echo_tasks.load_standalone_tasks(self.user_id, self.chat_id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["message_id"], "msg_st_1")
        self.assertEqual(len(loaded["items"]), 2)

        self.assertTrue(echo_tasks.clear_standalone_tasks(self.user_id, self.chat_id))
        self.assertIsNone(echo_tasks.load_standalone_tasks(self.user_id, self.chat_id))
        self.assertFalse(echo_tasks.clear_standalone_tasks(self.user_id, self.chat_id))

    def test_plan_tasks_codex_git_and_compaction_snapshot(self) -> None:
        self._init_session_db()
        plan_id = "plan-1000-abcd"
        plan_file = f"{plan_id}_migration.md"
        tasks_file = f"tasks_{plan_file}"

        repo = echo_codex_git.CodexRepo(
            self.user_id, self.chat_id, echo_constants.CODEX_WORKSPACE_PLANS
        )
        repo.commit_file(
            plan_file,
            "---\nplan_id: plan-1000-abcd\ngoal: \"Migration\"\nstatus: executing\n---\n# Plan\n",
            "Create plan",
        )
        repo.commit_file(
            tasks_file,
            "- [ ] `1` Phase A\n  - [x] `1.1` Étape A1\n  - [ ] `1.2` Étape A2\n",
            "Create tasks",
        )

        state = echo_state_manager.EchoStateManager(self.user_id, self.chat_id)
        state.save_resource(
            id=plan_id,
            name="Plan Migration",
            resource_type="plan",
            status="executing",
            git_tracked=True,
            storage_path=f"codex/plans/{plan_file}",
            message_id="msg_plan_1",
        )

        exec_plan = echo_tasks.find_executing_plan(self.user_id, self.chat_id)
        self.assertIsNotNone(exec_plan)
        assert exec_plan is not None
        self.assertEqual(exec_plan["plan_id"], plan_id)
        self.assertEqual(exec_plan["tasks_file"], tasks_file)

        loaded = asyncio.run(echo_tasks.load_plan_tasks(self.user_id, self.chat_id, plan_id))
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(len(loaded["items"]), 3)

        updated_items, _, _ = echo_tasks.apply_task_updates(
            loaded["items"], [{"id": "1.2", "status": "completed"}]
        )
        saved = asyncio.run(
            echo_tasks.save_plan_tasks(
                self.user_id, self.chat_id, plan_id, updated_items, commit_msg="Complete 1.2"
            )
        )
        self.assertTrue(saved["commit_sha"])
        res_row = state.get_resource(plan_id)
        self.assertIsNotNone(res_row)
        assert res_row is not None
        self.assertEqual(res_row["last_commit"], saved["commit_sha"])
        self.assertEqual(res_row["commit_msg"], "Complete 1.2")

        # Snapshot compaction avec plan executing prioritaire
        snap = echo_core.EchoCompactionEngine.build_sqlite_resources_snapshot(
            self.user_id, self.chat_id
        )
        self.assertIn(plan_id, snap)
        self.assertIn("2/2 feuilles terminées", snap)

        # Fallback compaction sur standalone_tasks si aucun plan executing
        state.update_resource_status(plan_id, "success")
        st_items = echo_tasks.normalize_input_tasks(["Tâche standalone"])
        echo_tasks.save_standalone_tasks(self.user_id, self.chat_id, st_items, message_id="m_live")
        snap_st = echo_core.EchoCompactionEngine.build_sqlite_resources_snapshot(
            self.user_id, self.chat_id
        )
        self.assertIn("CHECKLIST SESSION", snap_st)
        self.assertIn("Tâche standalone", snap_st)

    def test_gc_purges_dead_standalone_tasks_and_respects_dry_run(self) -> None:
        db_path = self._init_session_db()
        items = echo_tasks.normalize_input_tasks(["Tâche morte"])
        echo_tasks.save_standalone_tasks(
            self.user_id, self.chat_id, items, message_id="m_dead"
        )
        with closing(sqlite3.connect(db_path)) as sconn:
            sconn.execute(
                "INSERT INTO message_shadows (message_id, role, full_parts_json, updated_at) "
                "VALUES ('m_dead', 'user', '[]', 100)"
            )
            sconn.execute(
                "INSERT INTO message_shadows (message_id, role, full_parts_json, updated_at) "
                "VALUES ('m_live', 'user', '[]', 100)"
            )
            sconn.commit()

        webui_db = self._init_webui_db(
            self.chat_id,
            ["m_live"],
            tasks_json=json.dumps([{"id": "1", "content": "Tâche morte", "status": "pending"}]),
        )

        with closing(sqlite3.connect(webui_db)) as wconn:
            # 1. dry_run=True : ne modifie ni session.db ni webui.db
            res_dry = echo_session_gc.gc_session_db(
                db_path, wconn, self.chat_id, grace_ts=1000.0, dry_run=True
            )
            self.assertEqual(res_dry["counts"]["standalone_tasks"], 1)
            self.assertIsNotNone(echo_tasks.load_standalone_tasks(self.user_id, self.chat_id))
            row_w_dry = wconn.execute(
                "SELECT tasks FROM chat WHERE id = ?", (self.chat_id,)
            ).fetchone()
            self.assertNotEqual(row_w_dry[0], "[]")

            # 2. dry_run=False : supprime standalone_tasks et vide chat.tasks
            res_real = echo_session_gc.gc_session_db(
                db_path, wconn, self.chat_id, grace_ts=1000.0, dry_run=False
            )
            self.assertEqual(res_real["counts"]["standalone_tasks"], 1)
            self.assertIsNone(echo_tasks.load_standalone_tasks(self.user_id, self.chat_id))
            row_w_real = wconn.execute(
                "SELECT tasks FROM chat WHERE id = ?", (self.chat_id,)
            ).fetchone()
            self.assertEqual(row_w_real[0], "[]")

        # 3. Conserve standalone_tasks lié à un message vivant
        echo_tasks.save_standalone_tasks(
            self.user_id, self.chat_id, items, message_id="m_live"
        )
        with closing(sqlite3.connect(db_path)) as sconn:
            dead = echo_session_gc.DeadSet(
                message_ids={"m_dead"}, call_ids=set(), cumuls=set(), rag_seeds=set()
            )
            counts_keep = echo_session_gc.purge_dead_set(sconn, dead, dry_run=False)
            self.assertEqual(counts_keep["standalone_tasks"], 0)
        self.assertIsNotNone(echo_tasks.load_standalone_tasks(self.user_id, self.chat_id))

    def test_clone_and_partial_fork_standalone_and_tasks_md(self) -> None:
        orig_cid = "c_orig"
        new_cid_fork = "c_fork"
        new_cid_resume = "c_resume"
        orig_db = self._init_session_db(orig_cid)

        base_ts = int(time.time())
        t_cutoff = base_ts + 10
        t_post = base_ts + 200

        # Deux messages : t=t_cutoff (fork point) et t=t_post (au-delà du cutoff)
        with closing(sqlite3.connect(orig_db)) as conn:
            conn.execute(
                "INSERT INTO message_shadows (message_id, role, full_parts_json, updated_at) "
                "VALUES ('m1', 'user', '[]', ?)",
                (t_cutoff,),
            )
            conn.execute(
                "INSERT INTO message_shadows (message_id, role, full_parts_json, updated_at) "
                "VALUES ('m2', 'assistant', '[]', ?)",
                (t_post,),
            )
            conn.commit()

        # Standalone tasks posé à t_post (> cutoff)
        items = echo_tasks.normalize_input_tasks(["Post-cutoff task"])
        echo_tasks.save_standalone_tasks(self.user_id, orig_cid, items, message_id="m2")
        with closing(sqlite3.connect(orig_db)) as conn:
            conn.execute(
                "UPDATE echo_settings SET updated_at = ? WHERE key = 'standalone_tasks'",
                (t_post,),
            )
            conn.commit()

        # Plan Codex + tasks_*.md avec commit v1 (<= t_cutoff) puis commit v2 (> t_cutoff)
        plan_id = "plan-500-xyz"
        plan_file = f"{plan_id}_demo.md"
        tasks_file = f"tasks_{plan_file}"
        repo = echo_codex_git.CodexRepo(
            self.user_id, orig_cid, echo_constants.CODEX_WORKSPACE_PLANS
        )
        repo.commit_file(
            plan_file,
            f"---\nplan_id: {plan_id}\nchat_id: {orig_cid}\nstatus: executing\n---\n",
            "Plan v1",
        )
        repo.commit_file(tasks_file, "- [ ] `1` Tâche initiale\n", "Tasks v1")

        # Second commit daté après t_cutoff
        repo2 = echo_codex_git.CodexRepo(
            self.user_id, orig_cid, echo_constants.CODEX_WORKSPACE_PLANS
        )
        with mock.patch("time.time", return_value=float(t_post)):
            repo2.commit_file(
                tasks_file, "- [x] `1` Tâche initiale\n- [ ] `2` Post-fork\n", "Tasks v2"
            )

        state_orig = echo_state_manager.EchoStateManager(self.user_id, orig_cid)
        state_orig.save_resource(
            id=plan_id,
            name="Plan Demo",
            resource_type="plan",
            status="executing",
            git_tracked=True,
            storage_path=f"codex/plans/{plan_file}",
            message_id="m1",
        )

        # Fork partiel au message m1 (cutoff=t_cutoff)
        self._init_webui_db(new_cid_fork, ["m1"], tasks_json="[]")
        cutoff, is_partial = echo_session_clone.sync_cloned_session(
            self.user_id,
            orig_cid,
            new_cid_fork,
            forked_msg_id="m1",
            live_msg_ids={"m1"},
        )
        self.assertTrue(is_partial)
        self.assertEqual(cutoff, t_cutoff)
        # standalone_tasks post-cutoff purgé dans le fork
        self.assertIsNone(echo_tasks.load_standalone_tasks(self.user_id, new_cid_fork))
        # tasks_*.md restauré à l'état <= 100 (Tasks v1)
        fork_repo = echo_codex_git.CodexRepo(
            self.user_id, new_cid_fork, echo_constants.CODEX_WORKSPACE_PLANS
        )
        fork_tasks = fork_repo.read_file(tasks_file)
        self.assertIsNotNone(fork_tasks)
        assert fork_tasks is not None
        self.assertIn("Tâche initiale", fork_tasks["content"])
        self.assertNotIn("Post-fork", fork_tasks["content"])
        # chat.tasks resynchronisé sur le plan executing du fork
        webui_db = os.path.join(self.tmpdir, "webui.db")
        with closing(sqlite3.connect(webui_db)) as wconn:
            w_row = wconn.execute(
                "SELECT tasks FROM chat WHERE id = ?", (new_cid_fork,)
            ).fetchone()
            w_tasks = json.loads(w_row[0])
            self.assertEqual(len(w_tasks), 1)
            self.assertEqual(w_tasks[0]["plan_id"], plan_id)
            self.assertEqual(w_tasks[0]["status"], "pending")

        # Reprise de session (purge_conversational_state purge standalone_tasks)
        with closing(sqlite3.connect(
            echo_paths.get_echo_db_path(self.user_id, orig_cid)
        )) as oconn:
            oconn.execute("DELETE FROM echo_resources WHERE id = ?", (plan_id,))
            oconn.commit()
        self._init_webui_db(new_cid_resume, ["m1"], tasks_json="[]")
        echo_session_clone.sync_resumed_session(self.user_id, orig_cid, new_cid_resume)
        self.assertIsNone(echo_tasks.load_standalone_tasks(self.user_id, new_cid_resume))


if __name__ == "__main__":
    unittest.main()
