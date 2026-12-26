# -*- coding: utf-8 -*-
"""Tests anti-régression du Lot 3 Hard Fork : echo_host_store Apache 2.0, frontière AST 0 import open_webui et élagage backend Niveau 2."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
OWUI_PKG_DIR = BACKEND_DIR / "open_webui"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import (  # noqa: E402
    build_sqlalchemy_stubs,
    init_host_webui_db,
    load_module_with_stubs,
)
import echo_host_store  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class TestHardForkLot3StaticBoundary(unittest.TestCase):
    """Vérifications statiques : licence, frontière AST Apache 2.0, élagage backend & manifests."""

    def test_host_store_license_and_version_header(self) -> None:
        host_store_path = LIBS_DIR / "echo_host_store.py"
        self.assertTrue(host_store_path.is_file())
        content = host_store_path.read_text(encoding="utf-8")
        self.assertIn("# SPDX-License-Identifier: Apache-2.0", content)
        self.assertIn("version:", content)
        self.assertIn("# Historique des versions :", content)
        self.assertRegex(content, r"(?m)^# \d+\.\d+\.\d+\.\d+:")

    def test_zero_open_webui_imports_in_echo_dirs(self) -> None:
        dirs = (
            "10-owui-pipes",
            "11-owui-filters",
            "12-owui-tools",
            "13-owui-actions",
            "14-owui-libs",
            "15-owui-events",
        )
        violations: list[str] = []
        for dname in dirs:
            dpath = REPO_ROOT / dname
            if not dpath.is_dir():
                continue
            for pyf in sorted(dpath.rglob("*.py")):
                if "__pycache__" in pyf.parts:
                    continue
                tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
                rel = pyf.relative_to(REPO_ROOT).as_posix()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name == "open_webui" or alias.name.startswith("open_webui."):
                                violations.append(f"{rel}:{node.lineno}: import {alias.name}")
                    elif isinstance(node, ast.ImportFrom):
                        mod = node.module or ""
                        if mod == "open_webui" or mod.startswith("open_webui."):
                            violations.append(f"{rel}:{node.lineno}: from {mod}")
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
                                violations.append(f"{rel}:{node.lineno}: {fname}({arg0.value!r})")
        self.assertEqual(violations, [], f"Imports open_webui interdits: {violations}")

    def test_dead_backend_files_removed_and_manifests_cleaned(self) -> None:
        removed = (
            "tools/builtin.py",
            "tools/knowledge_fs.py",
            "utils/ask_user.py",
            "utils/timers.py",
            "utils/subagents.py",
            "utils/tool_search.py",
            "utils/voice_avatar.py",
            "utils/skill_files.py",
            "utils/skills.py",
            "utils/browser.py",
        )
        for rel in removed:
            self.assertFalse((OWUI_PKG_DIR / rel).exists(), f"{rel} aurait dû être supprimé")
        self.assertTrue((OWUI_PKG_DIR / "utils" / "webhook.py").is_file())

        self.assertFalse(
            (BACKEND_DIR / "requirements-slim.txt").exists(),
            "requirements-slim.txt doit être supprimé",
        )
        manifests = (
            BACKEND_DIR / "requirements.txt",
            REPO_ROOT / "16-docker-echo-webui" / "pyproject.toml",
        )
        for mp in manifests:
            txt = mp.read_text(encoding="utf-8")
            self.assertNotIn("rank-bm25", txt, str(mp))
            self.assertNotIn("google-re2", txt, str(mp))
            self.assertNotIn("regex==", txt, str(mp))
            self.assertIn("uvicorn[standard]", txt, str(mp))
        ci_req = (REPO_ROOT / "ci" / "requirements-ci.txt").read_text(encoding="utf-8")
        self.assertIn("websockets", ci_req)

    def test_post_pruning_boot_and_config_integrity(self) -> None:
        # 1. migrations/env.py <-> internal/db.py (AST)
        env_path = OWUI_PKG_DIR / "migrations" / "env.py"
        db_path = OWUI_PKG_DIR / "internal" / "db.py"
        env_src = env_path.read_text(encoding="utf-8")
        env_tree = ast.parse(env_src, filename=str(env_path))
        self.assertNotIn("enable_iam_token_auth", env_src)

        db_src = db_path.read_text(encoding="utf-8")
        db_tree = ast.parse(db_src, filename=str(db_path))
        db_symbols: set[str] = set()

        def _collect_symbols(nodes: list[ast.stmt]) -> None:
            for node in nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    db_symbols.add(node.name)
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            db_symbols.add(target.id)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    db_symbols.add(node.target.id)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    for alias in node.names:
                        if alias.name != "*":
                            db_symbols.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(node, (ast.If, ast.Try, ast.With)):
                    _collect_symbols(node.body)
                    if isinstance(node, (ast.If, ast.Try)):
                        _collect_symbols(node.orelse)
                    if isinstance(node, ast.Try):
                        for handler in node.handlers:
                            _collect_symbols(handler.body)
                        _collect_symbols(node.finalbody)

        _collect_symbols(db_tree.body)
        for node in ast.walk(env_tree):
            if isinstance(node, ast.ImportFrom) and node.module == "open_webui.internal.db":
                for alias in node.names:
                    self.assertIn(
                        alias.name,
                        db_symbols,
                        f"Symbole manquant dans internal/db.py : {alias.name}",
                    )

        # 2. Dockerfile
        ui_dir = REPO_ROOT / "16-docker-echo-webui"
        dockerfile_src = (ui_dir / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY --chown=$UID:$GID ./backend/requirements.txt ./", dockerfile_src)
        self.assertNotIn("requirements*.txt", dockerfile_src)

        # 3. config.py defaults
        config_src = (OWUI_PKG_DIR / "config.py").read_text(encoding="utf-8")
        self.assertIn(
            "ENABLE_MESSAGE_RATING = os.getenv('ENABLE_MESSAGE_RATING', 'False').lower() == 'true'",
            config_src,
        )
        self.assertIn(
            "ENABLE_CODE_EXECUTION = os.getenv('ENABLE_CODE_EXECUTION', 'False').lower() == 'true'",
            config_src,
        )
        self.assertIn(
            "ENABLE_CODE_INTERPRETER = os.getenv('ENABLE_CODE_INTERPRETER', 'False').lower() == 'true'",
            config_src,
        )
        self.assertIn("CODE_EXECUTION_ENGINE = os.getenv('CODE_EXECUTION_ENGINE', 'jupyter')", config_src)
        self.assertIn("CODE_INTERPRETER_ENGINE = os.getenv('CODE_INTERPRETER_ENGINE', 'jupyter')", config_src)

        # 4. ResponseMessage.svelte
        resp_msg_src = (
            ui_dir / "src" / "lib" / "components" / "chat" / "Messages" / "ResponseMessage.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("($config?.features.enable_message_rating ?? false)", resp_msg_src)
        self.assertNotIn("($config?.features.enable_message_rating ?? true)", resp_msg_src)

        # 5. src/routes/(app)/+layout.svelte
        layout_src = (ui_dir / "src" / "routes" / "(app)" / "+layout.svelte").read_text(encoding="utf-8")
        self.assertNotIn("getTerminalServers", layout_src)

        # 6. 01-config/webui-settings.json
        settings_path = REPO_ROOT / "01-config" / "webui-settings.json"
        settings_data = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertNotIn("features.enable_tool_servers", settings_data)
        self.assertFalse(
            any(v == "pyodide" for v in settings_data.values()),
            "Aucune valeur 'pyodide' ne doit subsister dans webui-settings.json",
        )
        for key in (
            "rag.content_extraction_engine",
            "rag.datalab_marker_use_llm",
            "rag.mistral_ocr_api_base_url",
        ):
            self.assertIn(key, settings_data)

        # 7. 00-echo-scripts/echo-globals.sh
        globals_src = (REPO_ROOT / "00-echo-scripts" / "echo-globals.sh").read_text(encoding="utf-8")
        self.assertIn('ECHO_DOCKER_WORKER="$ECHO_ROOT/docker-coding-worker"', globals_src)
        self.assertIn('ECHO_DOCKER_BROWSER="$ECHO_ROOT/docker-browser-worker"', globals_src)


class TestHardForkLot3HostStoreFunctional(unittest.IsolatedAsyncioTestCase):
    """Tests fonctionnels réels sur un webui.db SQLite WAL temporaire."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "webui.db"
        init_host_webui_db(self.db_path, include_chat_message_data=True)
        self._env_patch = mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(self.db_path)})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        echo_host_store.reset_host_runtime()
        self.addCleanup(echo_host_store.reset_host_runtime)

    async def test_users_auths_config_folders_tags(self) -> None:
        u = await echo_host_store.HostUsers.insert_new_user(
            "u1", "Alice", "alice@example.com", role="user", profile_image_url="/a.png"
        )
        self.assertIsNotNone(u)
        self.assertEqual(await echo_host_store.HostUsers.get_num_users(), 1)

        now_sec = int(time.time())
        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute(
                'UPDATE "user" SET settings = ?, timezone = ? WHERE id = ?',
                (json.dumps({"ui": {"widescreenMode": True}}), "UTC", "u1"),
            )
            conn.execute(
                "INSERT INTO auth (id, email, password, active, session_stamp) VALUES (?, ?, 'hash', 1, 'st1')",
                ("u1", "alice@example.com"),
            )
            conn.execute(
                "INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                ("automations.max_count", json.dumps(1), now_sec),
            )
            conn.commit()

        loaded = await echo_host_store.HostUsers.get_user_by_id("u1")
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded.settings.ui["widescreenMode"])

        auth = await echo_host_store.HostAuths.get_auth_by_id("u1")
        self.assertIsNotNone(auth)
        self.assertTrue(auth.active)
        self.assertEqual(auth.session_stamp, "st1")

        self.assertEqual(await echo_host_store.HostConfig.get("automations.max_count"), 1)
        self.assertEqual(await echo_host_store.HostConfig.get("missing.key", "fallback"), "fallback")

        folder = await echo_host_store.HostFolders.insert_new_folder(
            "u1", echo_host_store.HostFolderForm(name="Travail")
        )
        self.assertIsNotNone(folder)
        self.assertEqual(len(await echo_host_store.HostFolders.get_folders_by_user_id("u1")), 1)
        found_folder = await echo_host_store.HostFolders.get_folder_by_id_and_user_id(folder.id, "u1")
        self.assertEqual(found_folder.name, "Travail")

        await echo_host_store.HostTags.ensure_tags_exist(["Alpha Tag", "Orphan Tag"], "u1")
        self.assertEqual(len(await echo_host_store.HostTags.get_tags_by_user_id("u1")), 2)
        deleted_orphans = await echo_host_store.HostTags.delete_orphan_tags_for_user("u1")
        self.assertEqual(deleted_orphans, 2)

        self.assertTrue(await echo_host_store.HostUsers.delete_user_by_id("u1"))
        self.assertEqual(await echo_host_store.HostUsers.get_num_users(), 0)

    async def test_chats_messages_search_tags_tasks_upsert_delete(self) -> None:
        await echo_host_store.HostUsers.insert_new_user("u1", "Alice", "alice@example.com")
        now_sec = int(time.time())
        form = echo_host_store.HostChatForm(
            chat={
                "title": "Projet Alpha",
                "tags": ["Alpha"],
                "models": ["echo-orchestrator"],
                "history": {
                    "currentId": "m2",
                    "messages": {
                        "m1": {
                            "id": "m1",
                            "role": "user",
                            "parentId": None,
                            "content": "Explique le protocole quartz souverain en détail.",
                            "timestamp": now_sec - 10,
                        },
                        "m2": {
                            "id": "m2",
                            "role": "assistant",
                            "parentId": "m1",
                            "content": "Le protocole quartz repose sur SQLite WAL.",
                            "done": True,
                            "timestamp": now_sec - 5,
                        },
                    },
                },
            }
        )
        created = await echo_host_store.HostChats.insert_new_chat("c1", "u1", form)
        self.assertIsNotNone(created)
        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            raw_chat_json = conn.execute("SELECT chat FROM chat WHERE id='c1'").fetchone()[0]
            self.assertNotIn("history", json.loads(raw_chat_json))
            conn.execute("UPDATE chat SET timer_at = ? WHERE id = 'c1'", (1234567890,))
            conn.commit()

        loaded = await echo_host_store.HostChats.get_chat_by_id_and_user_id("c1", "u1")
        self.assertEqual(loaded.chat["history"]["currentId"], "m2")
        self.assertEqual(loaded.chat["history"]["messages"]["m1"]["childrenIds"], ["m2"])

        projected = await echo_host_store.HostChats.list_projected_user_chats("u1")
        self.assertEqual(len(projected), 1)
        self.assertEqual(projected[0]["timer_at"], 1234567890)

        hits = await echo_host_store.HostChats.get_chats_by_user_id_and_search_text("u1", "quartz")
        self.assertEqual([h.id for h in hits], ["c1"])
        snippets = await echo_host_store.HostChats.get_chat_search_snippets(["c1"], "u1", "quartz")
        self.assertIn("quartz", snippets["c1"].lower())

        await echo_host_store.HostChats.update_chat_tags_by_id("c1", ["Alpha", "Beta"], {"id": "u1"})
        tagged = await echo_host_store.HostChats.get_chat_list_by_user_id_and_tag_name("u1", "beta")
        self.assertEqual([c.id for c in tagged], ["c1"])
        counts = await echo_host_store.HostChats.count_chats_by_tag_ids_and_user_id(["alpha", "beta", "gamma"], "u1")
        self.assertEqual(counts, {"alpha": 1, "beta": 1, "gamma": 0})

        tasks_payload = [{"id": "1", "content": "Étape 1", "status": "in_progress"}]
        await echo_host_store.HostChats.update_chat_tasks_by_id("c1", tasks_payload)
        self.assertEqual(await echo_host_store.HostChats.get_chat_tasks_by_id("c1"), tasks_payload)

        await echo_host_store.HostChats.upsert_message_to_chat_by_id_and_message_id(
            "c1", "m2", {"content": "Contenu mis à jour", "done": True, "meta": {"ok": True}}
        )
        msg_map = await echo_host_store.HostChatMessages.get_messages_map_by_chat_id("c1")
        self.assertEqual(msg_map["m2"]["content"], "Contenu mis à jour")
        self.assertEqual(msg_map["m2"]["meta"], {"ok": True})

        self.assertTrue(await echo_host_store.HostChats.delete_chat_by_id_and_user_id("c1", "u1"))
        self.assertIsNone(await echo_host_store.HostChats.get_chat_by_id("c1"))

    async def test_calendar_and_automations_end_to_end(self) -> None:
        await echo_host_store.HostUsers.insert_new_user("u1", "Alice", "alice@example.com", role="user")
        user_ctx = {"id": "u1", "role": "user", "timezone": "UTC"}

        # Calendrier : auto-création 'Personal', search, attendees, update, delete
        created_raw = await echo_host_store.create_calendar_event(
            title="Sync ECHO",
            start="2026-06-01 10:00",
            end="2026-06-01 11:00",
            description="Revue Lot 3",
            location="Salle A",
            reminder_minutes=15,
            __user__=user_ctx,
        )
        ev = json.loads(created_raw)
        self.assertNotIn("error", ev, created_raw)
        self.assertEqual(ev["reminder_minutes"], 15)

        now_ns = int(time.time_ns())
        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            cal_name = conn.execute("SELECT name FROM calendar WHERE id = ?", (ev["calendar_id"],)).fetchone()[0]
            self.assertEqual(cal_name, "Personal")
            conn.execute(
                "INSERT INTO calendar_event_attendee (id, event_id, user_id, status, created_at, updated_at) "
                "VALUES ('att1', ?, 'u2', 'accepted', ?, ?)",
                (ev["id"], now_ns, now_ns),
            )
            conn.execute(
                "INSERT INTO config (key, value, updated_at) VALUES ('automations.max_count', '1', ?)",
                (int(time.time()),),
            )
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat, meta, created_at, updated_at) "
                "VALUES ('chan1', 'u1', 'Canal', '{}', ?, ?, ?)",
                (json.dumps({"is_channel": True}), int(time.time()), int(time.time())),
            )
            conn.commit()

        ev_rec = await echo_host_store.HostCalendarEvents.get_event_by_id(ev["id"])
        self.assertEqual(ev_rec.attendees[0].model_dump()["status"], "accepted")

        found_raw = await echo_host_store.search_calendar_events(
            query="ECHO",
            start="2026-06-01 00:00",
            end="2026-06-02 00:00",
            __user__=user_ctx,
        )
        self.assertEqual(len(json.loads(found_raw)), 1)

        upd_raw = await echo_host_store.update_calendar_event(
            event_id=ev["id"],
            title="Sync ECHO v2",
            is_cancelled=True,
            __user__=user_ctx,
        )
        self.assertTrue(json.loads(upd_raw)["is_cancelled"])
        del_raw = await echo_host_store.delete_calendar_event(event_id=ev["id"], __user__=user_ctx)
        self.assertTrue(json.loads(del_raw)["deleted"])

        # Automations : rejet SECONDLY, auto-promotion canal, rejet persistent_chat, limite max_count
        bad_rrule = json.loads(
            await echo_host_store.create_automation("Bad", "P", "RRULE:FREQ=SECONDLY", __user__=user_ctx)
        )
        self.assertIn("error", bad_rrule)

        bad_persistent = json.loads(
            await echo_host_store.create_automation(
                "BadPers",
                "P",
                "RRULE:FREQ=DAILY",
                target_type="persistent_chat",
                target_chat_id="chan1",
                __user__=user_ctx,
            )
        )
        self.assertIn("error", bad_persistent)

        auto_created = json.loads(
            await echo_host_store.create_automation(
                "Veille",
                "Analyse",
                "RRULE:FREQ=DAILY",
                folder_id="ignored",
                target_type="existing_chat",
                target_chat_id="chan1",
                __user__=user_ctx,
            )
        )
        self.assertNotIn("error", auto_created)
        self.assertEqual(auto_created["data"]["target"]["type"], "channel")
        self.assertIsNone(auto_created["folder_id"])

        over_limit = json.loads(
            await echo_host_store.create_automation("Second", "P", "RRULE:FREQ=DAILY", __user__=user_ctx)
        )
        self.assertIn("error", over_limit)

        listed = await echo_host_store.HostAutomations.search_automations("u1", query="veille")
        self.assertEqual(listed.total, 1)

        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute(
                "INSERT INTO automation_run (id, automation_id, chat_id, status, created_at) VALUES ('r1', ?, 'chan1', 'queued', ?)",
                (auto_created["id"], now_ns),
            )
            conn.execute(
                "INSERT INTO automation_run (id, automation_id, chat_id, status, created_at) VALUES ('r2', ?, 'chan1', 'running', ?)",
                (auto_created["id"], now_ns),
            )
            conn.commit()
        active_runs = await echo_host_store.HostAutomations.get_active_runs_by_chat_ids(["chan1"])
        self.assertEqual(active_runs["chan1"], "running")

        upd_auto = json.loads(
            await echo_host_store.update_automation(auto_created["id"], name="Veille Maj", __user__=user_ctx)
        )
        self.assertEqual(upd_auto["name"], "Veille Maj")
        toggled = json.loads(await echo_host_store.toggle_automation(auto_created["id"], __user__=user_ctx))
        self.assertFalse(toggled["is_active"])
        deleted = json.loads(await echo_host_store.delete_automation(auto_created["id"], __user__=user_ctx))
        self.assertTrue(deleted["deleted"])

    async def test_automation_empty_and_zero_config_limits(self) -> None:
        """Non-régression : valeurs vides ('""') ou '0' dans automations.max_count/min_interval pour non-admin."""
        await echo_host_store.HostUsers.insert_new_user(
            "u_nonadmin", "Bob", "bob@example.com", role="user"
        )
        user_ctx = {"id": "u_nonadmin", "role": "user", "timezone": "UTC"}
        now_sec = int(time.time())

        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                [
                    ("automations.max_count", '""', now_sec),
                    ("automations.min_interval", '""', now_sec),
                ],
            )
            conn.commit()

        created = json.loads(
            await echo_host_store.create_automation(
                "Test Empty",
                "Prompt",
                "RRULE:FREQ=DAILY",
                __user__=user_ctx,
            )
        )
        self.assertNotIn("error", created, created)
        self.assertTrue(created.get("id"))

        updated = json.loads(
            await echo_host_store.update_automation(
                created["id"],
                rrule="RRULE:FREQ=WEEKLY",
                __user__=user_ctx,
            )
        )
        self.assertNotIn("error", updated, updated)

        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                [
                    ("automations.max_count", "0", now_sec),
                    ("automations.min_interval", "0", now_sec),
                ],
            )
            conn.commit()

        created_zero = json.loads(
            await echo_host_store.create_automation(
                "Test Zero",
                "Prompt 2",
                "RRULE:FREQ=DAILY",
                __user__=user_ctx,
            )
        )
        self.assertNotIn("error", created_zero, created_zero)
        self.assertTrue(created_zero.get("id"))

    async def test_host_runtime_bridge_and_chat_turn_lock(self) -> None:
        emitted: list[tuple[str, dict, str | None]] = []

        async def _fake_decode(token: str, redis=None):
            return "u-bridge" if token == "valid-tok" else None

        async def _fake_emit(event: str, data, room=None):
            emitted.append((event, data, room))

        echo_host_store.register_host_runtime(
            decode_and_validate_token=_fake_decode,
            emit_socket_event=_fake_emit,
        )
        self.assertEqual(await echo_host_store.HostRuntime.decode_and_validate_token("valid-tok"), "u-bridge")
        self.assertIsNone(await echo_host_store.HostRuntime.decode_and_validate_token("bad-tok"))
        await echo_host_store.sio_proxy.emit("events", {"ok": True}, room="user:u-bridge")
        self.assertEqual(emitted, [("events", {"ok": True}, "user:u-bridge")])

        echo_host_store.reset_host_runtime()
        self.assertIsNone(echo_host_store.HostRuntime.get_app())

        # Chargement isolé de open_webui/utils/chat_id.py pour vérifier get_chat_turn_lock
        spec = importlib.util.spec_from_file_location("echo_test_chat_id", str(OWUI_PKG_DIR / "utils" / "chat_id.py"))
        assert spec and spec.loader
        chat_id_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(chat_id_mod)
        lock_a = chat_id_mod.get_chat_turn_lock("chat-lock-1")
        lock_b = chat_id_mod.get_chat_turn_lock("chat-lock-1")
        lock_c = chat_id_mod.get_chat_turn_lock("chat-lock-2")
        self.assertIs(lock_a, lock_b)
        self.assertIsNot(lock_a, lock_c)

    async def test_chat_search_exact_phrases_vs_free_text(self) -> None:
        """Option 2B : expressions exactes entre guillemets "..." vs recherche libre dans HostChats."""
        await echo_host_store.HostUsers.insert_new_user("u1", "Alice", "alice@example.com", role="user")
        now_sec = int(time.time())

        def _make_chat_form(title: str, msg_id: str, content: str, ts: int) -> echo_host_store.HostRecord:
            return echo_host_store.HostRecord(
                chat={
                    "title": title,
                    "history": {
                        "currentId": msg_id,
                        "messages": {
                            msg_id: {
                                "id": msg_id,
                                "parentId": None,
                                "childrenIds": [],
                                "role": "assistant",
                                "content": content,
                                "done": True,
                                "timestamp": ts,
                            }
                        },
                    },
                }
            )

        await echo_host_store.HostChats.insert_new_chat(
            "chat_a", "u1", _make_chat_form("Chat A", "ma1", "Resultat [TEST-UI] valide", now_sec - 30)
        )
        await echo_host_store.HostChats.insert_new_chat(
            "chat_b",
            "u1",
            _make_chat_form("Chat B", "mb1", "Analyse pour attestation et suite du suivi", now_sec - 20),
        )
        await echo_host_store.HostChats.insert_new_chat(
            "chat_c", "u1", _make_chat_form("Chat C", "mc1", "Requete foo [TEST-UI] bar", now_sec - 10)
        )

        # Expression exacte avec crochets : A et C uniquement (pas B)
        hits_bracket = await echo_host_store.HostChats.get_chats_by_user_id_and_search_text("u1", '"[TEST-UI]"')
        self.assertEqual({h.id for h in hits_bracket}, {"chat_a", "chat_c"})
        snippets = await echo_host_store.HostChats.get_chat_search_snippets(
            ["chat_a", "chat_b", "chat_c"], "u1", '"[TEST-UI]"'
        )
        self.assertEqual(set(snippets.keys()), {"chat_a", "chat_c"})
        self.assertIn("[TEST-UI]", snippets["chat_a"])
        self.assertIn("[TEST-UI]", snippets["chat_c"])

        # Expression exacte sans crochets : A et C uniquement (pas B)
        hits_plain = await echo_host_store.HostChats.get_chats_by_user_id_and_search_text("u1", '"TEST-UI"')
        self.assertEqual({h.id for h in hits_plain}, {"chat_a", "chat_c"})

        # Combinaison terme libre + expression exacte : C uniquement
        hits_combo = await echo_host_store.HostChats.get_chats_by_user_id_and_search_text("u1", 'foo "[TEST-UI]"')
        self.assertEqual([h.id for h in hits_combo], ["chat_c"])

        # Recherche libre sans guillemets (Option 2B) : comportement historique préservé (A, B et C)
        hits_free = await echo_host_store.HostChats.get_chats_by_user_id_and_search_text("u1", "TEST-UI")
        self.assertEqual({h.id for h in hits_free}, {"chat_a", "chat_b", "chat_c"})

        # Expression exacte inexistante : aucun fallback sur jetons éclatés
        hits_miss = await echo_host_store.HostChats.get_chats_by_user_id_and_search_text("u1", '"[NONEXISTENT-XYZ]"')
        self.assertEqual(hits_miss, [])
        snippets_miss = await echo_host_store.HostChats.get_chat_search_snippets(
            ["chat_a", "chat_b", "chat_c"], "u1", '"[NONEXISTENT-XYZ]"'
        )
        self.assertEqual(snippets_miss, {})

    async def test_row_to_user_and_ensure_user_model_edge_cases(self) -> None:
        """Durcissement _row_to_user + frontière ensure_user_model (cas limites Pydantic v2)."""
        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute('DROP TABLE "user"')
            conn.execute(
                """
                CREATE TABLE "user" (
                    id TEXT PRIMARY KEY,
                    email TEXT UNIQUE,
                    username TEXT,
                    role TEXT,
                    name TEXT,
                    profile_image_url TEXT,
                    date_of_birth TEXT,
                    timezone TEXT,
                    info TEXT,
                    variables TEXT,
                    settings TEXT,
                    oauth TEXT,
                    scim TEXT,
                    last_active_at INTEGER,
                    updated_at INTEGER,
                    created_at INTEGER
                )
                """
            )
            conn.execute(
                """
                INSERT INTO "user" (
                    id, email, role, name, date_of_birth, settings, info, oauth, scim,
                    last_active_at, updated_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "u-edge",
                    None,
                    None,
                    None,
                    "",
                    '{"ui":"invalid","theme":"dark"}',
                    '["not_a_dict"]',
                    '"bad"',
                    "123",
                    None,
                    0,
                    0,
                ),
            )
            conn.commit()

        host_rec = await echo_host_store.HostUsers.get_user_by_id("u-edge")
        self.assertIsNotNone(host_rec)
        self.assertEqual(host_rec.email, "")
        self.assertEqual(host_rec.role, "user")
        self.assertEqual(host_rec.name, "")
        self.assertIsNone(host_rec.date_of_birth)
        self.assertEqual(host_rec.settings.ui, {})
        self.assertIsNone(host_rec.info)
        self.assertIsNone(host_rec.oauth)
        self.assertIsNone(host_rec.scim)
        self.assertEqual(host_rec.last_active_at, 0)
        self.assertEqual(host_rec.updated_at, 0)
        self.assertEqual(host_rec.created_at, 0)

        # Chargement isolé de open_webui/models/users.py sans dépendre du runtime complet ni de sqlalchemy
        class _FakeBase:
            pass

        _noop = lambda *args, **kwargs: None  # noqa: E731
        sa_stubs = build_sqlalchemy_stubs(force=True)
        sa_stubs["sqlalchemy.orm"].declarative_base = lambda: _FakeBase

        fake_env = types.ModuleType("open_webui.env")
        fake_env.DATABASE_USER_ACTIVE_STATUS_UPDATE_INTERVAL = 0

        fake_db = types.ModuleType("open_webui.internal.db")
        fake_db.Base = _FakeBase
        fake_db.JSONField = object()
        fake_db.get_async_db_context = _noop

        fake_misc = types.ModuleType("open_webui.utils.misc")
        fake_misc.throttle = lambda *args, **kwargs: (lambda fn: fn)

        fake_validate = types.ModuleType("open_webui.utils.validate")
        fake_validate.validate_image_url = lambda url: url

        stubs = {
            **sa_stubs,
            "open_webui": types.ModuleType("open_webui"),
            "open_webui.env": fake_env,
            "open_webui.internal": types.ModuleType("open_webui.internal"),
            "open_webui.internal.db": fake_db,
            "open_webui.utils": types.ModuleType("open_webui.utils"),
            "open_webui.utils.misc": fake_misc,
            "open_webui.utils.validate": fake_validate,
        }
        mod_name = "echo_test_owui_users"
        users_mod = load_module_with_stubs(
            mod_name,
            OWUI_PKG_DIR / "models" / "users.py",
            stubs,
            include_sqlalchemy_stubs=False,
        )
        sys.modules.pop(mod_name, None)

        UserModel = users_mod.UserModel
        ensure_user_model = users_mod.ensure_user_model

        model = ensure_user_model(host_rec)
        self.assertIsInstance(model, UserModel)
        self.assertIs(ensure_user_model(model), model)
        self.assertIsNone(ensure_user_model(None))

        from_dict = ensure_user_model(
            {
                "id": "u1",
                "email": None,
                "name": None,
                "role": None,
                "last_active_at": None,
                "updated_at": 1,
                "created_at": 1,
            }
        )
        self.assertIsInstance(from_dict, UserModel)
        self.assertEqual(from_dict.email, "")
        self.assertEqual(from_dict.name, "")
        self.assertEqual(from_dict.role, "pending")
        self.assertEqual(from_dict.last_active_at, 0)

        with self.assertRaises(TypeError):
            ensure_user_model(123)


if __name__ == "__main__":
    unittest.main()
