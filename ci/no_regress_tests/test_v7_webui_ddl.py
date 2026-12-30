# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression Lot V7-01 (D1 / SD1.1) : DDL souverain webui.db, PRAGMAs WAL et UDF LIKE Unicode."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_host_store  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


_EXPECTED_TABLES = {
    "config",
    "user",
    "auth",
    "auth_session",
    "oauth_session",
    "api_key",
    "access_grant",
    "chat",
    "file",
    "chat_message",
    "chat_file",
    "chat_view_state",
    "shared_chat",
    "folder",
    "tag",
    "model",
    "model_history",
    "function",
    "function_history",
    "tool",
    "tool_history",
    "prompt",
    "prompt_history",
    "notification",
    "automation",
    "automation_run",
    "calendar",
    "calendar_event",
    "calendar_event_attendee",
}

_EXPECTED_CHAT_MESSAGE_COLUMNS = {
    "id",
    "chat_id",
    "user_id",
    "role",
    "parent_id",
    "content",
    "output",
    "model_id",
    "files",
    "sources",
    "embeds",
    "meta",
    "done",
    "status_history",
    "error",
    "usage",
    "context_summary",
    "data",
    "created_at",
    "updated_at",
}

_SQLITE_PRAGMA_ENV_KEYS = (
    "DATABASE_ENABLE_SQLITE_WAL",
    "DATABASE_SQLITE_PRAGMA_BUSY_TIMEOUT",
    "DATABASE_SQLITE_PRAGMA_SYNCHRONOUS",
    "DATABASE_SQLITE_PRAGMA_TEMP_STORE",
    "DATABASE_SQLITE_PRAGMA_CACHE_SIZE",
    "DATABASE_SQLITE_PRAGMA_MMAP_SIZE",
    "DATABASE_SQLITE_PRAGMA_JOURNAL_SIZE_LIMIT",
)


class TestV7WebuiDdl(unittest.TestCase):
    """Couverture SD1.1 / F-D1-01 / F-D1-02 / F-D1-42(SD1.1) / F-D1-43 / F-D1-45."""

    def test_fresh_db_creates_29_tables_columns_and_indexes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "nested" / "sub" / "webui.db"
            self.assertFalse(db_path.exists())

            first = echo_host_store.ensure_webui_db_schema(str(db_path))
            self.assertEqual(first["tables_total"], 29)
            self.assertEqual(first["tables_created"], 29)
            self.assertEqual(first["columns_added"], 0)
            self.assertGreater(first["indexes_created"], 0)
            self.assertEqual(first["timer_at_backfilled"], 0)

            with echo_host_store.open_webui_db(readonly=True, db_path=str(db_path)) as conn:
                tables = {
                    str(r["name"])
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertEqual(tables, _EXPECTED_TABLES)

                cm_cols = {
                    str(r["name"])
                    for r in conn.execute('PRAGMA table_info("chat_message")').fetchall()
                }
                self.assertEqual(cm_cols, _EXPECTED_CHAT_MESSAGE_COLUMNS)
                self.assertIn("context_summary", cm_cols)
                self.assertIn("data", cm_cols)
                self.assertNotIn("annotation", cm_cols)

                indexes = {
                    str(r["name"])
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                expected_indexes = {
                    "uq_user_email_lower",
                    "ix_file_created_at_id",
                    "ix_file_user_id_created_at_id",
                    "ix_file_updated_at_id",
                    "ix_file_user_id_updated_at_id",
                    "timer_at_idx",
                    "user_id_timer_at_idx",
                    "ix_notification_unseen",
                }
                self.assertTrue(expected_indexes.issubset(indexes), expected_indexes - indexes)

                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                self.assertEqual(integrity, "ok")
                fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
                self.assertEqual(fk_errors, [])

            # 2e passage strictement idempotent
            second = echo_host_store.ensure_webui_db_schema(str(db_path))
            self.assertEqual(
                second,
                {
                    "tables_total": 29,
                    "tables_created": 0,
                    "columns_added": 0,
                    "indexes_created": 0,
                    "timer_at_backfilled": 0,
                },
            )

    def test_pragmas_wal_defaults_env_override_and_readonly_mode(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k not in _SQLITE_PRAGMA_ENV_KEYS}
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "webui.db"
            with mock.patch.dict(os.environ, clean_env, clear=True):
                with echo_host_store.open_webui_db(readonly=False, db_path=str(db_path)) as conn:
                    self.assertEqual(str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")
                    self.assertEqual(int(conn.execute("PRAGMA busy_timeout").fetchone()[0]), 30000)
                    self.assertEqual(int(conn.execute("PRAGMA synchronous").fetchone()[0]), 1)
                    self.assertEqual(int(conn.execute("PRAGMA foreign_keys").fetchone()[0]), 1)
                    self.assertEqual(int(conn.execute("PRAGMA temp_store").fetchone()[0]), 2)
                    self.assertEqual(int(conn.execute("PRAGMA cache_size").fetchone()[0]), -65536)
                    self.assertGreaterEqual(int(conn.execute("PRAGMA mmap_size").fetchone()[0]), 0)
                    self.assertEqual(int(conn.execute("PRAGMA journal_size_limit").fetchone()[0]), 67108864)
                    conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
                    conn.commit()

                # Override valide
                with mock.patch.dict(
                    os.environ,
                    {
                        "DATABASE_SQLITE_PRAGMA_BUSY_TIMEOUT": "12000",
                        "DATABASE_SQLITE_PRAGMA_SYNCHRONOUS": "FULL",
                    },
                    clear=False,
                ):
                    with echo_host_store.open_webui_db(readonly=False, db_path=str(db_path)) as conn:
                        self.assertEqual(int(conn.execute("PRAGMA busy_timeout").fetchone()[0]), 12000)
                        self.assertEqual(int(conn.execute("PRAGMA synchronous").fetchone()[0]), 2)

                # Valeur invalide rejetée -> repli sur défaut
                with mock.patch.dict(
                    os.environ,
                    {
                        "DATABASE_SQLITE_PRAGMA_BUSY_TIMEOUT": "DROP TABLE user",
                        "DATABASE_SQLITE_PRAGMA_SYNCHRONOUS": "DROP TABLE user",
                    },
                    clear=False,
                ):
                    with echo_host_store.open_webui_db(readonly=False, db_path=str(db_path)) as conn:
                        self.assertEqual(int(conn.execute("PRAGMA busy_timeout").fetchone()[0]), 30000)
                        self.assertEqual(int(conn.execute("PRAGMA synchronous").fetchone()[0]), 1)

                # Mode readonly strict : lecture OK, busy_timeout appliqué, écriture refusée
                with echo_host_store.open_webui_db(readonly=True, db_path=str(db_path)) as ro_conn:
                    self.assertEqual(int(ro_conn.execute("PRAGMA busy_timeout").fetchone()[0]), 30000)
                    self.assertEqual(ro_conn.execute("SELECT COUNT(*) FROM probe").fetchone()[0], 0)
                    with self.assertRaises(sqlite3.OperationalError):
                        ro_conn.execute("INSERT INTO probe (id) VALUES (1)")

    def test_unicode_like_udf_case_insensitive_and_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "webui.db"
            with echo_host_store.open_webui_db(readonly=False, db_path=str(db_path)) as conn:
                conn.execute("CREATE TABLE items (title TEXT)")
                conn.executemany(
                    "INSERT INTO items (title) VALUES (?)",
                    [("Écho Français",), ("100%_exact",), ("100axexact",)],
                )
                conn.commit()

                # Insensibilité à la casse Unicode
                rows_echo = [
                    r["title"]
                    for r in conn.execute("SELECT title FROM items WHERE title LIKE '%écho%'").fetchall()
                ]
                self.assertEqual(rows_echo, ["Écho Français"])

                rows_fr = [
                    r["title"]
                    for r in conn.execute("SELECT title FROM items WHERE title LIKE '%FRANÇAIS%'").fetchall()
                ]
                self.assertEqual(rows_fr, ["Écho Français"])

                # Caractère ESCAPE pour littéraux '%' et '_'
                rows_esc = [
                    r["title"]
                    for r in conn.execute(
                        "SELECT title FROM items WHERE title LIKE ? ESCAPE ?",
                        (r"100\%\_exact", "\\"),
                    ).fetchall()
                ]
                self.assertEqual(rows_esc, ["100%_exact"])

                # Escape orphelin en fin de motif -> False (0)
                orphan = conn.execute(
                    "SELECT ? LIKE ? ESCAPE ?",
                    ("ab\\", "ab\\", "\\"),
                ).fetchone()[0]
                self.assertEqual(orphan, 0)

                # Valeur ou motif NULL -> None
                self.assertIsNone(conn.execute("SELECT NULL LIKE '%a'").fetchone()[0])
                self.assertIsNone(conn.execute("SELECT 'a' LIKE NULL").fetchone()[0])

    def test_v6_ebkp1_minimal_migration_no_drop_table_and_timer_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "webui_v6.db"
            with closing(sqlite3.connect(str(db_path))) as raw:
                raw.executescript(
                    """
                    CREATE TABLE alembic_version (version_num TEXT NOT NULL);
                    INSERT INTO alembic_version VALUES ('d4c1a8e37b62');

                    CREATE TABLE "group" (id TEXT PRIMARY KEY NOT NULL, name TEXT);
                    INSERT INTO "group" VALUES ('g1', 'Team Alpha');

                    CREATE TABLE group_member (id TEXT PRIMARY KEY NOT NULL, group_id TEXT, user_id TEXT);
                    INSERT INTO group_member VALUES ('gm1', 'g1', 'u1');

                    CREATE TABLE comment (id TEXT PRIMARY KEY NOT NULL, body TEXT);
                    INSERT INTO comment VALUES ('c1', 'legacy note');

                    CREATE TABLE knowledge_file (id TEXT PRIMARY KEY NOT NULL, file_id TEXT);
                    INSERT INTO knowledge_file VALUES ('kf1', 'f_keep');

                    CREATE TABLE "user" (
                        id TEXT PRIMARY KEY NOT NULL,
                        email TEXT,
                        name TEXT NOT NULL DEFAULT ''
                    );
                    INSERT INTO "user" (id, email, name) VALUES ('u1', 'u1@echo.local', 'User 1');

                    CREATE TABLE auth (
                        id TEXT PRIMARY KEY NOT NULL,
                        email TEXT,
                        password TEXT
                    );
                    INSERT INTO auth (id, email, password) VALUES ('u1', 'u1@echo.local', 'hash');

                    CREATE TABLE chat (
                        id TEXT PRIMARY KEY NOT NULL,
                        user_id TEXT,
                        title TEXT,
                        meta TEXT DEFAULT '{}'
                    );
                    INSERT INTO chat (id, user_id, title, meta) VALUES
                        ('ch1', 'u1', 'Pending timer', '{"type":"timer","status":"pending","timer_at":1770000000}'),
                        ('ch2', 'u1', 'Done timer', '{"type":"timer","status":"done","timer_at":1770000001}');

                    CREATE TABLE chat_message (
                        id TEXT PRIMARY KEY NOT NULL,
                        chat_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT
                    );
                    INSERT INTO chat_message (id, chat_id, role, content) VALUES ('m1', 'ch1', 'user', 'hi');

                    CREATE TABLE automation (
                        id TEXT PRIMARY KEY NOT NULL,
                        user_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        data TEXT NOT NULL
                    );
                    INSERT INTO automation (id, user_id, name, data) VALUES ('a1', 'u1', 'Auto 1', '{}');
                    """
                )
                raw.commit()

            stats = echo_host_store.ensure_webui_db_schema(str(db_path))
            self.assertGreater(stats["columns_added"], 0)
            self.assertEqual(stats["timer_at_backfilled"], 1)

            with echo_host_store.open_webui_db(readonly=True, db_path=str(db_path)) as conn:
                # Vérification colonnes ajoutées
                chat_cols = {str(r["name"]) for r in conn.execute('PRAGMA table_info("chat")').fetchall()}
                self.assertTrue(
                    {"timer_at", "tasks", "summary", "current_message_id", "last_read_at", "variables"}.issubset(
                        chat_cols
                    )
                )
                cm_cols = {str(r["name"]) for r in conn.execute('PRAGMA table_info("chat_message")').fetchall()}
                self.assertTrue({"data", "context_summary"}.issubset(cm_cols))
                auth_cols = {str(r["name"]) for r in conn.execute('PRAGMA table_info("auth")').fetchall()}
                self.assertTrue({"mfa", "session_stamp"}.issubset(auth_cols))
                user_cols = {str(r["name"]) for r in conn.execute('PRAGMA table_info("user")').fetchall()}
                self.assertTrue(
                    {
                        "presence_state",
                        "status_emoji",
                        "status_message",
                        "status_expires_at",
                        "info",
                        "variables",
                        "settings",
                        "oauth",
                        "scim",
                    }.issubset(user_cols)
                )
                auto_cols = {str(r["name"]) for r in conn.execute('PRAGMA table_info("automation")').fetchall()}
                self.assertIn("folder_id", auto_cols)

                # Vérification backfill timer_at
                ch1_timer = conn.execute("SELECT timer_at FROM chat WHERE id = 'ch1'").fetchone()["timer_at"]
                ch2_timer = conn.execute("SELECT timer_at FROM chat WHERE id = 'ch2'").fetchone()["timer_at"]
                self.assertEqual(ch1_timer, 1770000000)
                self.assertIsNone(ch2_timer)

                # Intégrité et clés étrangères
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

                # Préservation 100 % des tables héritées et de leurs lignes témoins
                self.assertEqual(conn.execute("SELECT version_num FROM alembic_version").fetchone()[0], "d4c1a8e37b62")
                self.assertEqual(conn.execute('SELECT name FROM "group" WHERE id = \'g1\'').fetchone()[0], "Team Alpha")
                self.assertEqual(conn.execute("SELECT user_id FROM group_member WHERE id = 'gm1'").fetchone()[0], "u1")
                self.assertEqual(conn.execute("SELECT body FROM comment WHERE id = 'c1'").fetchone()[0], "legacy note")
                self.assertEqual(
                    conn.execute("SELECT file_id FROM knowledge_file WHERE id = 'kf1'").fetchone()[0],
                    "f_keep",
                )

    def test_duplicate_user_email_lower_raises_without_mutating_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dup_users.db"
            with closing(sqlite3.connect(str(db_path))) as raw:
                raw.execute(
                    """
                    CREATE TABLE "user" (
                        id TEXT PRIMARY KEY NOT NULL,
                        email TEXT,
                        name TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                raw.executemany(
                    'INSERT INTO "user" (id, email, name) VALUES (?, ?, ?)',
                    [
                        ("u1", "Alice@Echo.local", "Alice Upper"),
                        ("u2", "alice@echo.local", "Alice Lower"),
                    ],
                )
                raw.commit()

            with self.assertRaises(ValueError):
                echo_host_store.ensure_webui_db_schema(str(db_path))

            with closing(sqlite3.connect(str(db_path))) as raw:
                raw.row_factory = sqlite3.Row
                rows = [
                    (r["id"], r["email"])
                    for r in raw.execute('SELECT id, email FROM "user" ORDER BY id').fetchall()
                ]
                self.assertEqual(
                    rows,
                    [("u1", "Alice@Echo.local"), ("u2", "alice@echo.local")],
                )
                idx = raw.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name='uq_user_email_lower'"
                ).fetchone()
                self.assertIsNone(idx)

    def test_foreign_key_cascades_and_notification_check_constraints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fk_checks.db"
            echo_host_store.ensure_webui_db_schema(str(db_path))

            with echo_host_store.open_webui_db(readonly=False, db_path=str(db_path)) as conn:
                conn.execute("INSERT INTO chat (id, user_id, title) VALUES ('c1', 'u1', 'Chat 1')")
                conn.execute("INSERT INTO file (id, user_id, filename) VALUES ('f1', 'u1', 'a.txt')")
                conn.execute("INSERT INTO file (id, user_id, filename) VALUES ('f2', 'u1', 'b.txt')")
                conn.execute(
                    "INSERT INTO chat_message (id, chat_id, role, content) VALUES ('m1', 'c1', 'user', 'hello')"
                )
                conn.execute(
                    "INSERT INTO chat_file (id, user_id, chat_id, file_id, created_at, updated_at) "
                    "VALUES ('cf1', 'u1', 'c1', 'f1', 1, 1)"
                )
                conn.execute(
                    "INSERT INTO shared_chat (id, chat_id, user_id, title) VALUES ('sc1', 'c1', 'u1', 'Shared')"
                )
                conn.commit()

                # Cascade chat -> chat_message, chat_file, shared_chat
                conn.execute("DELETE FROM chat WHERE id = 'c1'")
                conn.commit()
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM chat_message").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM chat_file").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM shared_chat").fetchone()[0], 0)

                # Cascade file -> chat_file
                conn.execute("INSERT INTO chat (id, user_id, title) VALUES ('c2', 'u1', 'Chat 2')")
                conn.execute(
                    "INSERT INTO chat_file (id, user_id, chat_id, file_id, created_at, updated_at) "
                    "VALUES ('cf2', 'u1', 'c2', 'f2', 1, 1)"
                )
                conn.commit()
                conn.execute("DELETE FROM file WHERE id = 'f2'")
                conn.commit()
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM chat_file").fetchone()[0], 0)

                # CHECK actor_type invalide
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO notification "
                        "(id, user_id, event_type, event_key, actor_type, data, created_at, updated_at) "
                        "VALUES ('n1', 'u1', 'evt', 'k1', 'robot', '{}', 1, 1)"
                    )

                # CHECK resource_type sans resource_id
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO notification "
                        "(id, user_id, event_type, event_key, actor_type, resource_type, data, created_at, updated_at) "
                        "VALUES ('n2', 'u1', 'evt', 'k2', 'system', 'chat', '{}', 1, 1)"
                    )

    def test_admin_and_user_manager_sql_contracts_and_legacy_wrappers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "contracts.db"
            echo_host_store.ensure_webui_db_schema(str(db_path))

            with echo_host_store.open_webui_db(readonly=False, db_path=str(db_path)) as conn:
                conn.execute(
                    'INSERT INTO "user" (id, name, email, role, created_at) '
                    "VALUES ('u1', 'Admin', 'admin@echo.local', 'admin', 100)"
                )
                conn.execute("INSERT INTO chat (id, user_id) VALUES ('c1', 'u1')")
                conn.execute(
                    "INSERT INTO file (id, user_id, data) VALUES ('f_keep', 'u1', ?)",
                    (json.dumps({"content": "keep-me", "name": "k.txt"}),),
                )
                conn.execute(
                    "INSERT INTO file (id, user_id, data) VALUES ('f_drop', 'u1', ?)",
                    (json.dumps({"content": "purge-me", "name": "d.txt"}),),
                )
                conn.execute("CREATE TABLE knowledge_file (id TEXT PRIMARY KEY, file_id TEXT)")
                conn.execute("INSERT INTO knowledge_file (id, file_id) VALUES ('kf1', 'f_keep')")
                conn.commit()

                # Contrats SQL directs utilisés par 20-docker-admin-manager / 27-docker-user-manager
                u_rows = conn.execute('SELECT id, name, email, role, created_at FROM "user"').fetchall()
                self.assertEqual(len(u_rows), 1)
                self.assertEqual(u_rows[0]["email"], "admin@echo.local")
                self.assertEqual(len(conn.execute("SELECT id, user_id FROM chat").fetchall()), 1)
                self.assertEqual(len(conn.execute("SELECT id, user_id FROM file").fetchall()), 2)
                for tbl in ("chat", "file", "chat_message"):
                    cols = {str(r["name"]) for r in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()}
                    self.assertIn("user_id", cols)

            # Wrappers historiques compatibles
            with mock.patch.object(echo_host_store, "resolve_webui_db_path", return_value=str(db_path)):
                self.assertFalse(echo_host_store.ensure_chat_message_data_column())
                purged = echo_host_store.ensure_file_table_indexes_and_purge_legacy_content(
                    echo_host_store._WEBUI_FILE_INDEX_DDLS,
                    purge_content=True,
                )
                self.assertEqual(purged, 1)

            with echo_host_store.open_webui_db(readonly=True, db_path=str(db_path)) as conn:
                f_keep = json.loads(
                    conn.execute("SELECT data FROM file WHERE id = 'f_keep'").fetchone()["data"]
                )
                f_drop = json.loads(
                    conn.execute("SELECT data FROM file WHERE id = 'f_drop'").fetchone()["data"]
                )
                self.assertEqual(f_keep["content"], "keep-me")
                self.assertNotIn("content", f_drop)
                self.assertEqual(f_drop["name"], "d.txt")

            # Wrapper ensure_chat_message_data_column ajoute réellement 'data' si absente
            legacy_db = Path(tmp) / "legacy_cm.db"
            with closing(sqlite3.connect(str(legacy_db))) as raw:
                raw.execute("CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT)")
                raw.commit()
            with mock.patch.object(echo_host_store, "resolve_webui_db_path", return_value=str(legacy_db)):
                self.assertTrue(echo_host_store.ensure_chat_message_data_column())
                self.assertFalse(echo_host_store.ensure_chat_message_data_column())

        # Vérification statique stricte : aucune instruction de suppression de table dans echo_host_store.py
        src = (LIBS_DIR / "echo_host_store.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\bDROP\s+TABLE\b", src, re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
