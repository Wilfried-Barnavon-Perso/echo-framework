# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression Lot V7-02 (D1 / SD1.2a) : DAOs souverains echo_host_store."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_host_store as ehs  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()

_ENV_KEYS = (
    "ECHO_WEBUI_DB_PATH",
    "OAUTH_SESSION_TOKEN_ENCRYPTION_KEY",
    "WEBUI_SECRET_KEY",
    "DATABASE_USER_ACTIVE_STATUS_UPDATE_INTERVAL",
    "ENABLE_PERSISTENT_CONFIG",
    "ENABLE_OAUTH_PERSISTENT_CONFIG",
)


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _make_valid_chat_view_state(
    *,
    tabs: list[dict] | None = None,
    groups: list[dict] | None = None,
    history: list[str] | None = None,
    active_group_id: str = "g1",
    active_id: str = "t1",
    layout: dict | None = None,
    selected_terminal_id: str | None = None,
) -> dict:
    if tabs is None:
        tabs = [
            {"id": "t1", "kind": "chat"},
            {"id": "t2", "kind": "terminal"},
        ]
    if groups is None:
        groups = [
            {"id": "g1", "tabIds": ["t1"], "activeId": "t1"},
            {"id": "g2", "tabIds": ["t2"], "activeId": "t2"},
        ]
    if history is None:
        history = ["t1", "t2"]
    if layout is None:
        layout = {
            "type": "split",
            "id": "s1",
            "direction": "horizontal",
            "ratio": 0.5,
            "first": {"type": "group", "groupId": "g1"},
            "second": {"type": "group", "groupId": "g2"},
        }
    return {
        "schemaVersion": 1,
        "selectedTerminalId": selected_terminal_id,
        "panels": {
            "tabs": tabs,
            "groups": groups,
            "history": history,
            "activeGroupId": active_group_id,
            "activeId": active_id,
            "layout": layout,
        },
    }


class _HostStoreTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "webui.db")
        self._saved_env = {k: os.environ.get(k) for k in _ENV_KEYS}
        self._saved_defaults = dict(ehs.HostConfig.DEFAULTS)
        self._saved_persistent = ehs.HostConfig.PERSISTENT_ENABLED
        self._saved_oauth_persistent = ehs.HostConfig.OAUTH_PERSISTENT_ENABLED

        os.environ["ECHO_WEBUI_DB_PATH"] = self.db_path
        os.environ["WEBUI_SECRET_KEY"] = "unit-test-secret-key-placeholder"
        os.environ.pop("OAUTH_SESSION_TOKEN_ENCRYPTION_KEY", None)
        os.environ.pop("DATABASE_USER_ACTIVE_STATUS_UPDATE_INTERVAL", None)
        os.environ.pop("ENABLE_PERSISTENT_CONFIG", None)
        os.environ.pop("ENABLE_OAUTH_PERSISTENT_CONFIG", None)

        ehs.HostConfig.DEFAULTS = {}
        ehs.HostConfig.PERSISTENT_ENABLED = None
        ehs.HostConfig.OAUTH_PERSISTENT_ENABLED = None
        with ehs.HostUsers._LAST_ACTIVE_LOCK:
            ehs.HostUsers._LAST_ACTIVE_CACHE.clear()

        ehs.ensure_webui_db_schema(self.db_path)

    def tearDown(self) -> None:
        for k, val in self._saved_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        ehs.HostConfig.DEFAULTS = self._saved_defaults
        ehs.HostConfig.PERSISTENT_ENABLED = self._saved_persistent
        ehs.HostConfig.OAUTH_PERSISTENT_ENABLED = self._saved_oauth_persistent
        with ehs.HostUsers._LAST_ACTIVE_LOCK:
            ehs.HostUsers._LAST_ACTIVE_CACHE.clear()
        self._tmp.cleanup()


class TestV7HostConfig(_HostStoreTestBase):
    """Groupe 1 : HostConfig (F-D1-04)."""

    async def test_configure_get_many_namespace_and_non_persistent(self) -> None:
        ehs.HostConfig.configure(
            defaults={
                "ui.theme": "light",
                "app.name": "ECHO",
                "oauth.provider": "default-oauth",
                "ns%special.alpha": 1,
                "ns_special.beta": 2,
                "ns\\special.gamma": 3,
            },
            enable_persistent=True,
            enable_oauth_persistent=False,
        )
        await ehs.HostConfig.upsert(
            {
                "ui.theme": "dark",
                "ui.lang": "fr",
                "oauth.provider": "override-in-mem",
                "ns%special.alpha": 10,
                "ns_special.beta": 20,
                "ns\\special.gamma": 30,
                "nsXspecial.noise": 99,
            }
        )

        # oauth.* non persistant -> mis à jour en mémoire DEFAULTS uniquement
        self.assertEqual(await ehs.HostConfig.get("oauth.provider"), "override-in-mem")
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute("SELECT value FROM config WHERE key = 'oauth.provider'").fetchone()
            self.assertIsNone(row)

        many = await ehs.HostConfig.get_many("ui.theme", "app.name", "oauth.provider", "missing.key")
        self.assertEqual(
            many,
            {"ui.theme": "dark", "app.name": "ECHO", "oauth.provider": "override-in-mem"},
        )

        # Échappement strict de %, _ et \ dans get_namespace
        self.assertEqual(await ehs.HostConfig.get_namespace("ns%special"), {"ns%special.alpha": 10})
        self.assertEqual(await ehs.HostConfig.get_namespace("ns_special"), {"ns_special.beta": 20})
        self.assertEqual(await ehs.HostConfig.get_namespace("ns\\special"), {"ns\\special.gamma": 30})

        all_cfg = await ehs.HostConfig.get_all()
        self.assertEqual(all_cfg["ui.theme"], "dark")
        self.assertEqual(all_cfg["ui.lang"], "fr")
        self.assertEqual(all_cfg["app.name"], "ECHO")
        self.assertEqual(all_cfg["oauth.provider"], "override-in-mem")

        # Persistance globale désactivée
        ehs.HostConfig.configure(enable_persistent=False, enable_oauth_persistent=False)
        await ehs.HostConfig.upsert({"ui.theme": "solarized"})
        self.assertEqual(await ehs.HostConfig.get("ui.theme"), "solarized")
        with closing(sqlite3.connect(self.db_path)) as conn:
            raw = conn.execute("SELECT value FROM config WHERE key = 'ui.theme'").fetchone()[0]
            self.assertEqual(json.loads(raw), "dark")


class TestV7HostUsers(_HostStoreTestBase):
    """Groupe 2 : HostUsers (F-D1-05)."""

    async def test_queries_filters_oauth_settings_status_active_and_valid_ids(self) -> None:
        self.assertFalse(await ehs.HostUsers.has_users())
        self.assertIsNone(await ehs.HostUsers.get_first_user())

        u_user = await ehs.HostUsers.insert_new_user("u1", "Élodie Martin", "elodie@example.test", role="user")
        u_admin = await ehs.HostUsers.insert_new_user("u2", "Alice Admin", "alice@example.test", role="admin")
        await ehs.HostUsers.insert_new_user("u3", "Bob Pending", "bob@example.test", role="pending")
        await ehs.HostUsers.insert_new_user("eval_tmp_1", "Eval Bot", "eval@example.test", role="user")
        self.assertIsNotNone(u_user)
        self.assertIsNotNone(u_admin)

        # Même created_at -> tie-break role='admin' en premier
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute('UPDATE "user" SET created_at = 1000 WHERE id IN (?, ?)', ("u1", "u2"))
            conn.execute('UPDATE "user" SET created_at = 2000 WHERE id IN (?, ?)', ("u3", "eval_tmp_1"))
            conn.commit()

        self.assertTrue(await ehs.HostUsers.has_users())
        self.assertEqual((await ehs.HostUsers.get_first_user()).id, "u2")
        self.assertEqual(await ehs.HostUsers.get_num_regular_users(), 3)

        # get_users : Unicode LIKE, roles !pending, user_ids=[], pagination, whitelist tri
        empty = await ehs.HostUsers.get_users(filter={"user_ids": []})
        self.assertEqual(empty, {"users": [], "total": 0})

        res_uni = await ehs.HostUsers.get_users(filter={"query": "élodie"})
        self.assertEqual(res_uni["total"], 1)
        self.assertEqual(res_uni["users"][0].id, "u1")

        res_roles = await ehs.HostUsers.get_users(
            filter={"roles": ["!pending"]},
            sort={"order_by": "name", "direction": "asc"},
            skip=1,
            limit=1,
        )
        self.assertEqual(res_roles["total"], 3)
        self.assertEqual(len(res_roles["users"]), 1)

        with self.assertRaises(ValueError):
            await ehs.HostUsers.get_users(sort={"order_by": "password; DROP", "direction": "asc"})
        with self.assertRaises(ValueError):
            await ehs.HostUsers.get_users(sort={"order_by": "name", "direction": "sideways"})

        # OAuth sub str et int64
        await ehs.HostUsers.update_user_oauth_by_id("u1", "github", "9007199254740993")
        found_str = await ehs.HostUsers.get_user_by_oauth_sub("github", "9007199254740993")
        self.assertIsNotNone(found_str)
        self.assertEqual(found_str.id, "u1")

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                'UPDATE "user" SET oauth = ? WHERE id = ?',
                (json.dumps({"corp": {"sub": 1234567890123}}), "u2"),
            )
            conn.commit()
        found_int = await ehs.HostUsers.get_user_by_oauth_sub("corp", "1234567890123")
        self.assertIsNotNone(found_int)
        self.assertEqual(found_int.id, "u2")

        # update_user_settings_by_id patch fin ui + suppression None
        await ehs.HostUsers.update_user_settings_by_id(
            "u1",
            {"ui": {"theme": "dark", "compact": True}, "locale": "fr"},
        )
        u_patched = await ehs.HostUsers.update_user_settings_by_id(
            "u1",
            {"ui": {"compact": None, "font": "mono"}, "locale": None},
        )
        self.assertEqual(u_patched.settings.ui, {"theme": "dark", "font": "mono"})
        self.assertFalse(hasattr(u_patched.settings, "locale"))

        # update_user_status_by_id
        u_status = await ehs.HostUsers.update_user_status_by_id(
            "u1",
            status_emoji="🚀",
            status_message="Focus",
            status_expires_at=int(time.time()) + 3600,
        )
        self.assertIsNotNone(u_status)
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                'SELECT status_emoji, status_message, status_expires_at FROM "user" WHERE id = ?',
                ("u1",),
            ).fetchone()
            self.assertEqual(row[0], "🚀")
            self.assertEqual(row[1], "Focus")
            self.assertIsNotNone(row[2])

        # Throttling mémoire update_last_active_by_id
        os.environ["DATABASE_USER_ACTIVE_STATUS_UPDATE_INTERVAL"] = "600"
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute('UPDATE "user" SET last_active_at = 100 WHERE id = ?', ("u1",))
            conn.commit()
        await ehs.HostUsers.update_last_active_by_id("u1")
        with closing(sqlite3.connect(self.db_path)) as conn:
            first_ts = conn.execute('SELECT last_active_at FROM "user" WHERE id = ?', ("u1",)).fetchone()[0]
        self.assertGreater(first_ts, 100)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute('UPDATE "user" SET last_active_at = 50 WHERE id = ?', ("u1",))
            conn.commit()
        await ehs.HostUsers.update_last_active_by_id("u1")
        with closing(sqlite3.connect(self.db_path)) as conn:
            second_ts = conn.execute('SELECT last_active_at FROM "user" WHERE id = ?', ("u1",)).fetchone()[0]
        self.assertEqual(second_ts, 50)

        # Compteurs actifs & get_valid_user_ids
        now = int(time.time())
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute('UPDATE "user" SET last_active_at = ? WHERE id = ?', (now, "u2"))
            conn.execute('UPDATE "user" SET last_active_at = ? WHERE id = ?', (now - 3600, "u3"))
            conn.execute('UPDATE "user" SET last_active_at = ? WHERE id = ?', (10, "eval_tmp_1"))
            conn.commit()
        self.assertTrue(await ehs.HostUsers.is_user_active("u2"))
        self.assertFalse(await ehs.HostUsers.is_user_active("u3"))
        self.assertEqual(await ehs.HostUsers.get_active_user_count(), 1)
        self.assertGreaterEqual(await ehs.HostUsers.get_num_users_active_today(), 1)
        self.assertEqual(await ehs.HostUsers.get_valid_user_ids(["u2", "missing", "u1", "u2"]), ["u2", "u1"])

    async def test_delete_user_cascade_v7_and_v6_legacy_tables(self) -> None:
        now = int(time.time())
        await ehs.HostUsers.insert_new_user("del_u", "To Delete", "del@example.test", role="user")
        await ehs.HostUsers.insert_new_user("keep_u", "Keep", "keep@example.test", role="user")

        with closing(sqlite3.connect(self.db_path)) as conn:
            # Tables V6 héritées EBKP1
            conn.execute("CREATE TABLE group_member (group_id TEXT, user_id TEXT)")
            conn.execute("CREATE TABLE comment (id TEXT PRIMARY KEY, user_id TEXT, resource_type TEXT, resource_id TEXT)")
            conn.execute("CREATE TABLE comment_reaction (id TEXT PRIMARY KEY, comment_id TEXT, user_id TEXT)")

            conn.execute("INSERT INTO auth (id, email, password, active) VALUES ('del_u', 'del@example.test', 'x', 1)")
            conn.execute("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES ('c1', 'del_u', 't', '{}', ?, ?)", (now, now))
            conn.execute("INSERT INTO file (id, user_id, filename, created_at, updated_at) VALUES ('f1', 'del_u', 'a.txt', ?, ?)", (now, now))
            conn.execute("INSERT INTO chat_file (id, user_id, chat_id, file_id, created_at, updated_at) VALUES ('cf1', 'del_u', 'c1', 'f1', ?, ?)", (now, now))
            conn.execute("INSERT INTO chat_view_state (user_id, chat_id, state, updated_at) VALUES ('del_u', 'c1', '{}', ?)", (now,))
            conn.execute("INSERT INTO shared_chat (id, chat_id, user_id, title, chat, created_at, updated_at) VALUES ('sc1', 'c1', 'del_u', 't', '{}', ?, ?)", (now, now))
            conn.execute("INSERT INTO prompt (id, command, user_id, name, content, created_at, updated_at) VALUES ('p1', '/p1', 'del_u', 'P', 'C', ?, ?)", (now, now))
            conn.execute("INSERT INTO prompt_history (id, prompt_id, snapshot, user_id, created_at) VALUES ('ph1', 'p1', '{}', 'del_u', ?)", (now,))
            conn.execute("INSERT INTO api_key (id, user_id, key, created_at, updated_at) VALUES ('key_del_u', 'del_u', 'k-del', ?, ?)", (now, now))
            conn.execute("INSERT INTO auth_session (id, user_id, data, created_at, updated_at, expires_at) VALUES ('as1', 'del_u', '{}', ?, ?, ?)", (now, now, now + 3600))
            conn.execute("INSERT INTO oauth_session (id, user_id, provider, token, expires_at, created_at, updated_at) VALUES ('os1', 'del_u', 'gh', 'enc', ?, ?, ?)", (now + 3600, now, now))
            conn.execute("INSERT INTO notification (id, user_id, event_type, event_key, actor_type, data, created_at, updated_at) VALUES ('n1', 'del_u', 'system.announcement', 'ek1', 'system', '{}', ?, ?)", (now, now))
            conn.execute("INSERT INTO access_grant (id, resource_type, resource_id, principal_type, principal_id, permission, created_at) VALUES ('ag1', 'chat', 'c1', 'user', 'del_u', 'read', ?)", (now,))
            conn.execute(
                "INSERT INTO automation (id, user_id, name, data, is_active, created_at, updated_at) "
                "VALUES ('a1', 'del_u', 'A', ?, 1, ?, ?)",
                (json.dumps({"rrule": "FREQ=DAILY", "prompt": "hi"}), now, now),
            )
            conn.execute("INSERT INTO automation_run (id, automation_id, chat_id, status, created_at) VALUES ('ar1', 'a1', 'c1', 'ok', ?)", (now,))
            conn.execute("INSERT INTO calendar (id, user_id, name, created_at, updated_at) VALUES ('cal1', 'del_u', 'Cal', ?, ?)", (now, now))
            conn.execute("INSERT INTO calendar_event (id, calendar_id, user_id, title, start_at, created_at, updated_at) VALUES ('ev1', 'cal1', 'del_u', 'E', ?, ?, ?)", (now, now, now))
            conn.execute("INSERT INTO calendar_event_attendee (id, event_id, user_id, status, created_at, updated_at) VALUES ('ea1', 'ev1', 'keep_u', 'pending', ?, ?)", (now, now))
            conn.execute("INSERT INTO group_member (group_id, user_id) VALUES ('grp1', 'del_u')")
            conn.execute("INSERT INTO comment (id, user_id, resource_type, resource_id) VALUES ('cm1', 'del_u', 'chat', 'c1')")
            conn.execute("INSERT INTO comment_reaction (id, comment_id, user_id) VALUES ('cr1', 'cm1', 'keep_u')")
            conn.commit()

        self.assertTrue(await ehs.HostUsers.delete_user_by_id("del_u"))
        self.assertFalse(await ehs.HostUsers.delete_user_by_id("del_u"))

        with closing(sqlite3.connect(self.db_path)) as conn:
            for tbl in (
                "auth",
                "chat",
                "file",
                "chat_file",
                "chat_view_state",
                "shared_chat",
                "prompt",
                "prompt_history",
                "api_key",
                "auth_session",
                "oauth_session",
                "notification",
                "access_grant",
                "automation",
                "automation_run",
                "calendar",
                "calendar_event",
                "calendar_event_attendee",
                "group_member",
                "comment",
                "comment_reaction",
            ):
                cnt = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
                self.assertEqual(cnt, 0, f"Table {tbl} non purgée")
            self.assertIsNotNone(conn.execute('SELECT id FROM "user" WHERE id = "keep_u"').fetchone())


class TestV7HostApiKeys(_HostStoreTestBase):
    """Groupe 3 : HostApiKeys (F-D1-06)."""

    async def test_crud_rotation_uniqueness_and_expiration(self) -> None:
        await ehs.HostUsers.insert_new_user("u1", "User 1", "u1@example.test", role="user")
        await ehs.HostUsers.insert_new_user("u2", "User 2", "u2@example.test", role="user")

        self.assertTrue(await ehs.HostApiKeys.update_user_api_key_by_id("u1", "tok-alpha-1"))
        self.assertEqual(await ehs.HostApiKeys.get_user_api_key_by_id("u1"), "tok-alpha-1")
        self.assertEqual((await ehs.HostApiKeys.get_user_by_api_key("tok-alpha-1")).id, "u1")

        # ID déterministe key_<uid>
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute("SELECT id FROM api_key WHERE user_id = 'u1'").fetchone()
            self.assertEqual(row[0], "key_u1")

        # Unicité key entre utilisateurs
        self.assertFalse(await ehs.HostApiKeys.update_user_api_key_by_id("u2", "tok-alpha-1"))

        # Rotation
        self.assertTrue(await ehs.HostApiKeys.update_user_api_key_by_id("u1", "tok-alpha-2"))
        self.assertIsNone(await ehs.HostApiKeys.get_user_by_api_key("tok-alpha-1"))
        self.assertEqual((await ehs.HostApiKeys.get_user_by_api_key("tok-alpha-2")).id, "u1")

        # touch_api_key_last_used
        await ehs.HostApiKeys.touch_api_key_last_used("tok-alpha-2")
        with closing(sqlite3.connect(self.db_path)) as conn:
            lu = conn.execute("SELECT last_used_at FROM api_key WHERE user_id = 'u1'").fetchone()[0]
            self.assertIsNotNone(lu)

        # Clé expirée rejetée
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE api_key SET expires_at = ? WHERE user_id = 'u1'", (int(time.time()) - 10,))
            conn.commit()
        self.assertIsNone(await ehs.HostApiKeys.get_user_by_api_key("tok-alpha-2"))

        self.assertTrue(await ehs.HostApiKeys.delete_user_api_key_by_id("u1"))
        self.assertFalse(await ehs.HostApiKeys.delete_user_api_key_by_id("u1"))


class TestV7HostAuths(_HostStoreTestBase):
    """Groupe 4 : HostAuths & Helpers Crypto (F-D1-07)."""

    async def test_password_helpers_argon2_and_bcrypt(self) -> None:
        h_arg = ehs.hash_password("S3cur3-Pass!", algorithm="argon2")
        self.assertTrue(h_arg.startswith("$argon2"))
        self.assertTrue(ehs.verify_password("S3cur3-Pass!", h_arg))
        self.assertFalse(ehs.verify_password("wrong", h_arg))

        h_bc = ehs.hash_password("Bcrypt-Pass!", algorithm="bcrypt")
        self.assertTrue(h_bc.startswith(("$2a$", "$2b$", "$2y$")))
        self.assertTrue(ehs.verify_password("Bcrypt-Pass!", h_bc))
        self.assertFalse(ehs.verify_password("wrong", h_bc))

        with self.assertRaises(ValueError):
            ehs.hash_password("é" * 40, algorithm="bcrypt")  # 80 octets UTF-8 > 72
        with self.assertRaises(ValueError):
            ehs.hash_password("")

    async def test_authenticate_cwe208_cas_mfa_password_and_revocation(self) -> None:
        pw_hash = ehs.hash_password("Initial#123", algorithm="argon2")
        user = await ehs.HostAuths.insert_new_auth("alice@example.test", pw_hash, "Alice", role="user")
        self.assertIsNotNone(user)
        await ehs.HostAuths.insert_new_auth("bob@example.test", pw_hash, "Bob", role="user")

        seen_hashes: list[str] = []

        async def _verify(candidate: str) -> bool:
            seen_hashes.append(candidate)
            return ehs.verify_password("Initial#123", candidate)

        # Email inconnu -> verify_fn(PLACEHOLDER_HASH)
        res_unknown = await ehs.HostAuths.authenticate_user("nobody@example.test", _verify)
        self.assertIsNone(res_unknown)
        self.assertEqual(seen_hashes[-1], ehs.PLACEHOLDER_HASH)

        # Compte actif valide
        res_ok = await ehs.HostAuths.authenticate_user("ALICE@example.test", _verify)
        self.assertIsNotNone(res_ok)
        self.assertEqual(res_ok[0].id, user.id)
        self.assertEqual(seen_hashes[-1], pw_hash)

        # Compte inactif -> verify_fn(PLACEHOLDER_HASH)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE auth SET active = 0 WHERE id = ?", (user.id,))
            conn.commit()
        res_inactive = await ehs.HostAuths.authenticate_user("alice@example.test", _verify)
        self.assertIsNone(res_inactive)
        self.assertEqual(seen_hashes[-1], ehs.PLACEHOLDER_HASH)
        self.assertIsNone(await ehs.HostAuths.authenticate_user_by_email("alice@example.test"))

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE auth SET active = 1 WHERE id = ?", (user.id,))
            conn.commit()
        self.assertEqual((await ehs.HostAuths.authenticate_user_by_email("alice@example.test")).id, user.id)

        # update_email_by_id + rejet doublon
        self.assertFalse(await ehs.HostAuths.update_email_by_id(user.id, "BOB@example.test"))
        self.assertTrue(await ehs.HostAuths.update_email_by_id(user.id, "alice2@example.test"))
        self.assertEqual((await ehs.HostUsers.get_user_by_id(user.id)).email, "alice2@example.test")
        self.assertEqual((await ehs.HostAuths.get_auth_by_id(user.id)).email, "alice2@example.test")

        # update_mfa_by_id CAS concurrent (1 gagnant, 1 None)
        auth_snap = await ehs.HostAuths.get_auth_by_id(user.id)
        old_stamp = auth_snap.session_stamp
        r1, r2 = await asyncio.gather(
            ehs.HostAuths.update_mfa_by_id(
                auth_snap,
                {"enabled": True, "login_challenge": "c1", "reset_ticket": "rt1"},
                revoke=True,
            ),
            ehs.HostAuths.update_mfa_by_id(
                auth_snap,
                {"enabled": True, "login_challenge": "c2"},
                revoke=False,
            ),
        )
        outcomes = [r1, r2]
        winners = [x for x in outcomes if x is not None]
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        if winner is r1:
            self.assertNotEqual(winner.session_stamp, old_stamp)

        # update_user_password_by_id avec current_auth obsolète -> ValueError
        new_hash = ehs.hash_password("Updated#456", algorithm="argon2")
        with self.assertRaises(ValueError):
            await ehs.HostAuths.update_user_password_by_id(user.id, new_hash, current_auth=auth_snap)

        # update_user_password_by_id valide -> purge challenges MFA + nouveau session_stamp
        pre_pw_stamp = winner.session_stamp
        self.assertTrue(
            await ehs.HostAuths.update_user_password_by_id(user.id, new_hash, current_auth=winner)
        )
        post_pw_auth = await ehs.HostAuths.get_auth_by_id(user.id)
        self.assertNotEqual(post_pw_auth.session_stamp, pre_pw_stamp)
        self.assertNotIn("login_challenge", post_pw_auth.mfa or {})
        self.assertNotIn("reset_ticket", post_pw_auth.mfa or {})

        # Révocations ciblée & globale + delete_auth_by_id
        s_before = post_pw_auth.session_stamp
        self.assertTrue(await ehs.HostAuths.revoke_sessions_by_user_id(user.id))
        self.assertNotEqual((await ehs.HostAuths.get_auth_by_id(user.id)).session_stamp, s_before)

        revoked_ids = await ehs.HostAuths.revoke_all_sessions()
        self.assertIn(user.id, revoked_ids)
        self.assertEqual(len(revoked_ids), 2)

        self.assertTrue(await ehs.HostAuths.delete_auth_by_id(user.id))
        self.assertIsNone(await ehs.HostAuths.get_auth_by_id(user.id))
        self.assertIsNone(await ehs.HostUsers.get_user_by_id(user.id))


class TestV7HostAuthSessions(_HostStoreTestBase):
    """Groupe 5 : HostAuthSessions (F-D1-08)."""

    async def test_create_purge_cas_list_and_revoke(self) -> None:
        now = int(time.time())
        await ehs.HostAuthSessions.create(user_id="u1", expires_at=now - 10, data={"name": "expired"}, refresh_token_id="r0")
        s1 = await ehs.HostAuthSessions.create(user_id="u1", expires_at=now + 3600, data={"name": "first"}, refresh_token_id="r1")
        s2 = await ehs.HostAuthSessions.create(user_id="u1", expires_at=now + 3600, data={"name": "second"}, refresh_token_id="r2")
        await ehs.HostAuthSessions.create(user_id="u1", expires_at=now + 3600, data={"name": "no-refresh"}, refresh_token_id=None)

        # Expirée purgée automatiquement
        with closing(sqlite3.connect(self.db_path)) as conn:
            cnt_exp = conn.execute("SELECT COUNT(*) FROM auth_session WHERE expires_at <= ?", (now,)).fetchone()[0]
            self.assertEqual(cnt_exp, 0)
            conn.execute("UPDATE auth_session SET created_at = 100 WHERE id = ?", (s1.id,))
            conn.execute("UPDATE auth_session SET created_at = 200 WHERE id = ?", (s2.id,))
            conn.commit()

        listed = await ehs.HostAuthSessions.list("u1")
        self.assertEqual([item["id"] for item in listed], [s2.id, s1.id])
        self.assertEqual(listed[0]["name"], "second")

        # CAS change
        self.assertFalse(await ehs.HostAuthSessions.change(s1.id, expected_refresh_token_id="wrong", refresh_token_id="r1b"))
        self.assertFalse(await ehs.HostAuthSessions.change(s1.id, expected_user_id="wrong", refresh_token_id="r1b"))
        self.assertTrue(
            await ehs.HostAuthSessions.change(
                s1.id,
                expected_refresh_token_id="r1",
                expected_user_id="u1",
                refresh_token_id="r1b",
                data={"name": "rotated"},
            )
        )
        reloaded = await ehs.HostAuthSessions.get(s1.id)
        self.assertEqual(reloaded.refresh_token_id, "r1b")
        self.assertEqual(reloaded.data["name"], "rotated")

        self.assertTrue(await ehs.HostAuthSessions.revoke(s1.id, "u1"))
        self.assertIsNone(await ehs.HostAuthSessions.get(s1.id))


class TestV7HostOAuthSessions(_HostStoreTestBase):
    """Groupe 6 : HostOAuthSessions (F-D1-09)."""

    async def test_fernet_44char_and_sha256_derivation_crud_and_self_heal(self) -> None:
        fernet_key = Fernet.generate_key().decode("ascii")
        os.environ["OAUTH_SESSION_TOKEN_ENCRYPTION_KEY"] = fernet_key

        s1 = await ehs.HostOAuthSessions.create_session("u1", "github", {"access_token": "tok-1", "expires_at": int(time.time()) + 3600})
        s2 = await ehs.HostOAuthSessions.create_session("u1", "gitlab", {"access_token": "tok-2"})
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)

        got = await ehs.HostOAuthSessions.get_session_by_id(s1.id)
        self.assertEqual(got.token["access_token"], "tok-1")
        self.assertEqual((await ehs.HostOAuthSessions.get_session_by_id_and_user_id(s1.id, "u1")).id, s1.id)
        self.assertIsNone(await ehs.HostOAuthSessions.get_session_by_id_and_user_id(s1.id, "other"))
        self.assertEqual((await ehs.HostOAuthSessions.get_session_by_provider_and_user_id("github", "u1")).id, s1.id)

        updated = await ehs.HostOAuthSessions.update_session_by_id(s1.id, {"access_token": "tok-1-new"})
        self.assertEqual(updated.token["access_token"], "tok-1-new")

        # Clé arbitraire dérivée SHA-256 + auto-cicatrisation des sessions indéchiffrables
        os.environ["OAUTH_SESSION_TOKEN_ENCRYPTION_KEY"] = "arbitrary-short-passphrase-for-sha256"
        s3 = await ehs.HostOAuthSessions.create_session("u1", "oidc", {"access_token": "tok-3"})
        self.assertIsNotNone(s3)
        valid_sessions = await ehs.HostOAuthSessions.get_sessions_by_user_id("u1")
        self.assertEqual([s.id for s in valid_sessions], [s3.id])
        with closing(sqlite3.connect(self.db_path)) as conn:
            remaining = conn.execute("SELECT COUNT(*) FROM oauth_session WHERE user_id = 'u1'").fetchone()[0]
            self.assertEqual(remaining, 1)

        self.assertTrue(await ehs.HostOAuthSessions.delete_session_by_id(s3.id))
        await ehs.HostOAuthSessions.create_session("u1", "oidc", {"access_token": "tok-4"})
        await ehs.HostOAuthSessions.create_session("u1", "github", {"access_token": "tok-5"})
        await ehs.HostOAuthSessions.create_session("u2", "oidc", {"access_token": "tok-6"})
        self.assertTrue(await ehs.HostOAuthSessions.delete_sessions_by_user_id_and_provider("u1", "github"))
        self.assertTrue(await ehs.HostOAuthSessions.delete_sessions_by_provider("oidc"))
        await ehs.HostOAuthSessions.create_session("u1", "slack", {"access_token": "tok-7"})
        self.assertTrue(await ehs.HostOAuthSessions.delete_sessions_by_user_id("u1"))


class TestV7HostAccessGrants(_HostStoreTestBase):
    """Groupe 7 : HostAccessGrants (F-D1-10)."""

    async def test_anyone_grants_batch_and_replace_conn(self) -> None:
        with ehs.open_webui_db(readonly=False) as conn:
            ehs.HostAccessGrants.replace_access_grants_conn(
                conn,
                "prompt",
                "p1",
                [
                    {"principal_type": "anyone", "principal_id": "*", "permission": "read"},
                    {"principal_type": "anyone", "principal_id": "*", "permission": "write"},  # rejeté par normalisation
                    {"principal_type": "user", "principal_id": "u1", "permission": "write"},
                ],
            )
            conn.commit()

        self.assertTrue(await ehs.HostAccessGrants.has_anyone_access("prompt", "p1", "read"))
        self.assertFalse(await ehs.HostAccessGrants.has_anyone_access("prompt", "p1", "write"))
        self.assertTrue(await ehs.HostAccessGrants.has_access("anon_u", "prompt", "p1", "read"))
        self.assertFalse(await ehs.HostAccessGrants.has_access("anon_u", "prompt", "p1", "write"))
        self.assertIn("p1", await ehs.HostAccessGrants.get_accessible_resource_ids("anon_u", "prompt", permission="read"))
        self.assertNotIn("p1", await ehs.HostAccessGrants.get_accessible_resource_ids("anon_u", "prompt", permission="write"))

        by_one = await ehs.HostAccessGrants.get_grants_by_resource("prompt", "p1")
        self.assertEqual(len(by_one), 2)
        by_many = await ehs.HostAccessGrants.get_grants_by_resources("prompt", ["p1", "p_empty"])
        self.assertEqual(len(by_many["p1"]), 2)
        self.assertEqual(by_many["p_empty"], [])


class TestV7HostFiles(_HostStoreTestBase):
    """Groupe 8 : HostFiles (F-D1-18) — 20 méthodes publiques."""

    async def test_all_20_methods_sanitize_and_glob_escape(self) -> None:
        f1 = await ehs.HostFiles.insert_new_file(
            "u1",
            {
                "id": "f1",
                "filename": "report_100%.pdf",
                "path": "/tmp/f1.pdf",
                "hash": "h1",
                "data": {"text": "hello", "fn": lambda: 1, "bad": object()},
                "meta": {"content_type": [None, "application/pdf", "text/plain"], "cb": lambda: 2},
            },
        )
        self.assertIsNotNone(f1)
        self.assertEqual(f1.meta["content_type"], "application/pdf")
        self.assertNotIn("fn", f1.data)
        self.assertNotIn("bad", f1.data)
        self.assertNotIn("cb", f1.meta)

        f2 = await ehs.HostFiles.insert_new_file("u2", {"id": "f2", "filename": "notes_200X.txt", "path": "/tmp/f2.txt", "data": {}, "meta": {}})
        self.assertIsNotNone(f2)

        self.assertEqual((await ehs.HostFiles.get_file_by_id("f1")).id, "f1")
        self.assertEqual((await ehs.HostFiles.get_file_by_id_and_user_id("f1", "u1")).id, "f1")
        self.assertIsNone(await ehs.HostFiles.get_file_by_id_and_user_id("f1", "u2"))
        self.assertEqual((await ehs.HostFiles.get_file_metadata_by_id("f1")).hash, "h1")
        self.assertEqual(len(await ehs.HostFiles.get_files()), 2)
        self.assertEqual(await ehs.HostFiles.count_files_by_user_id(), 2)
        self.assertEqual(await ehs.HostFiles.count_files_by_user_id("u1"), 1)
        self.assertEqual(len(await ehs.HostFiles.get_files_by_ids(["f1", "f2"])), 2)
        self.assertEqual(await ehs.HostFiles.get_owner_ids_by_file_ids(["f1", "f2"]), {"f1": "u1", "f2": "u2"})
        links = await ehs.HostFiles.get_file_link_infos_by_ids(["f1"])
        self.assertEqual(links["f1"].path, "/tmp/f1.pdf")
        self.assertEqual(len(await ehs.HostFiles.get_file_metadatas_by_ids(["f1", "f2"])), 2)
        self.assertEqual(len(await ehs.HostFiles.get_files_by_user_id("u1")), 1)

        # Projection content=False sans data ni path
        lst_meta = await ehs.HostFiles.get_file_list(user_id="u1", content=False)
        self.assertEqual(lst_meta.total, 1)
        self.assertIsNone(lst_meta.items[0].data)
        self.assertIsNone(lst_meta.items[0].path)

        # Glob échappant % et _
        self.assertEqual([f.id for f in await ehs.HostFiles.search_files(filename="*100%.*")], ["f1"])
        self.assertEqual([f.id for f in await ehs.HostFiles.search_files(filename="notes_200?.txt")], ["f2"])
        self.assertEqual(await ehs.HostFiles.search_files(filename="notesX200X.txt"), [])

        # Updates
        u_hash = await ehs.HostFiles.update_file_hash_by_id("f1", "h2")
        self.assertEqual(u_hash.hash, "h2")
        u_data = await ehs.HostFiles.update_file_data_by_id("f1", {"extra": 42})
        self.assertEqual(u_data.data["extra"], 42)
        self.assertEqual(u_data.data["text"], "hello")
        u_meta = await ehs.HostFiles.update_file_metadata_by_id("f1", {"content_type": ["text/plain"], "tag": "ok"})
        self.assertEqual(u_meta.meta["content_type"], "text/plain")
        u_name = await ehs.HostFiles.update_file_name_by_id("f1", "renamed.pdf")
        self.assertEqual(u_name.filename, "renamed.pdf")
        self.assertEqual(u_name.meta["name"], "renamed.pdf")
        u_clear = await ehs.HostFiles.update_file_by_id("f1", hash=None)
        self.assertIsNone(u_clear.hash)

        self.assertTrue(await ehs.HostFiles.delete_file_by_id("f1"))
        self.assertFalse(await ehs.HostFiles.delete_file_by_id("f1"))
        self.assertTrue(await ehs.HostFiles.delete_all_files())
        self.assertEqual(await ehs.HostFiles.count_files_by_user_id(), 0)


class TestV7HostChatViews(_HostStoreTestBase):
    """Groupe 9 : HostChatViews (F-D1-14)."""

    async def test_validation_rejections_and_legacy_pruning(self) -> None:
        valid = _make_valid_chat_view_state()
        res = await ehs.HostChatViews.upsert("u1", "c1", valid)
        self.assertIn("updated_at", res)
        loaded = await ehs.HostChatViews.get("u1", "c1")
        self.assertEqual(loaded["panels"]["activeId"], "t1")

        # Rejets stricts
        bad_kind = _make_valid_chat_view_state(tabs=[{"id": "t1", "kind": "evil"}, {"id": "t2", "kind": "terminal"}])
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_kind)

        bad_ratio = _make_valid_chat_view_state()
        bad_ratio["panels"]["layout"]["ratio"] = float("nan")
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_ratio)

        bad_ratio_range = _make_valid_chat_view_state()
        bad_ratio_range["panels"]["layout"]["ratio"] = 1.0
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_ratio_range)

        bad_dup_tab = _make_valid_chat_view_state(tabs=[{"id": "t1", "kind": "chat"}, {"id": "t1", "kind": "terminal"}])
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_dup_tab)

        bad_orphan = _make_valid_chat_view_state(tabs=[{"id": "t1", "kind": "chat"}, {"id": "t2", "kind": "terminal"}, {"id": "t3", "kind": "files"}])
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_orphan)

        bad_dup_split = _make_valid_chat_view_state(
            tabs=[{"id": "t1", "kind": "chat"}, {"id": "t2", "kind": "terminal"}, {"id": "t3", "kind": "files"}],
            groups=[
                {"id": "g1", "tabIds": ["t1"], "activeId": "t1"},
                {"id": "g2", "tabIds": ["t2"], "activeId": "t2"},
                {"id": "g3", "tabIds": ["t3"], "activeId": "t3"},
            ],
            layout={
                "type": "split",
                "id": "s1",
                "direction": "horizontal",
                "ratio": 0.5,
                "first": {"type": "group", "groupId": "g1"},
                "second": {
                    "type": "split",
                    "id": "s1",
                    "direction": "vertical",
                    "ratio": 0.5,
                    "first": {"type": "group", "groupId": "g2"},
                    "second": {"type": "group", "groupId": "g3"},
                },
            },
        )
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_dup_split)

        bad_missing_leaf = _make_valid_chat_view_state()
        bad_missing_leaf["panels"]["layout"] = {"type": "group", "groupId": "g1"}
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(bad_missing_leaf)

        # Cycle d'objets Python en mémoire détecté AVANT deepcopy
        cyclic = _make_valid_chat_view_state()
        cyclic["panels"]["layout"]["first"] = cyclic["panels"]["layout"]
        with self.assertRaises(ValueError):
            ehs.validate_chat_view_state(cyclic)

        # Élagage silencieux comments & echo-vault à l'écriture (upsert)
        legacy = _make_valid_chat_view_state(
            tabs=[
                {"id": "t1", "kind": "chat"},
                {"id": "t_legacy1", "kind": "comments"},
                {"id": "t_legacy2", "kind": "echo-vault"},
            ],
            groups=[
                {"id": "g1", "tabIds": ["t1"], "activeId": "t1"},
                {"id": "g2", "tabIds": ["t_legacy1", "t_legacy2"], "activeId": "t_legacy1"},
            ],
            history=["t1", "t_legacy1"],
            active_group_id="g2",
            active_id="t_legacy1",
        )
        await ehs.HostChatViews.upsert("u1", "c_write", legacy)
        got_w = await ehs.HostChatViews.get("u1", "c_write")
        self.assertEqual([t["id"] for t in got_w["panels"]["tabs"]], ["t1"])
        self.assertEqual(got_w["panels"]["layout"], {"type": "group", "groupId": "g1"})
        self.assertEqual(got_w["panels"]["activeGroupId"], "g1")
        self.assertEqual(got_w["panels"]["activeId"], "t1")

        # Élagage silencieux à la lecture (archive brute EBKP1 V6)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO chat_view_state (user_id, chat_id, state, updated_at) VALUES (?, ?, ?, ?)",
                ("u1", "c_v6", json.dumps(legacy), int(time.time())),
            )
            conn.commit()
        got_v6 = await ehs.HostChatViews.get("u1", "c_v6")
        self.assertEqual([t["id"] for t in got_v6["panels"]["tabs"]], ["t1"])
        self.assertEqual(got_v6["panels"]["layout"], {"type": "group", "groupId": "g1"})


class TestV7HostSharedChats(_HostStoreTestBase):
    """Groupe 10 : HostSharedChats (F-D1-15)."""

    async def test_9_methods_share_mode_and_whitelist_sort(self) -> None:
        now = int(time.time())
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES ('c1', 'u1', 'Alpha_100%', '{\"messages\": [1]}', ?, ?)", (now, now))
            conn.execute("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES ('c2', 'u1', 'Beta', '{\"messages\": [2]}', ?, ?)", (now, now))
            conn.commit()

        sc1 = await ehs.HostSharedChats.create("c1", "u1", share_mode="continue")
        sc2 = await ehs.HostSharedChats.create("c2", "u1")
        self.assertEqual(sc1.share_mode, "continue")
        self.assertIsNone(sc2.share_mode)

        with self.assertRaises(ValueError):
            await ehs.HostSharedChats.create("c1", "u1", share_mode="invalid")

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE chat SET title = 'Alpha_100%_v2', chat = '{\"messages\": [1, 2]}' WHERE id = 'c1'")
            conn.commit()

        upd_keep = await ehs.HostSharedChats.update(sc1.id, preserve_mode=True)
        self.assertEqual(upd_keep.share_mode, "continue")
        self.assertEqual(upd_keep.title, "Alpha_100%_v2")

        upd_reset = await ehs.HostSharedChats.set_share_mode(sc1.id, None)
        self.assertIsNone(upd_reset.share_mode)
        with self.assertRaises(ValueError):
            await ehs.HostSharedChats.set_share_mode(sc1.id, "evil")

        self.assertEqual((await ehs.HostSharedChats.get_by_id(sc1.id)).id, sc1.id)
        self.assertEqual((await ehs.HostSharedChats.get_by_chat_id("c1")).id, sc1.id)

        filtered = await ehs.HostSharedChats.get_by_user_id(
            "u1",
            filter={"query": "100%", "order_by": "title", "direction": "asc"},
        )
        self.assertEqual([x.id for x in filtered], [sc1.id])
        with self.assertRaises(ValueError):
            await ehs.HostSharedChats.get_by_user_id("u1", filter={"order_by": "id; DROP"})
        with self.assertRaises(ValueError):
            await ehs.HostSharedChats.get_by_user_id("u1", filter={"direction": "random"})

        self.assertTrue(await ehs.HostSharedChats.delete_by_id(sc1.id))
        sc1b = await ehs.HostSharedChats.create("c1", "u1")
        self.assertTrue(await ehs.HostSharedChats.delete_by_chat_id(sc1b.chat_id))
        self.assertTrue(await ehs.HostSharedChats.delete_all_by_user_id("u1"))


class TestV7HostPrompts(_HostStoreTestBase):
    """Groupe 11 : HostPrompts + prompt_history (F-D1-25, F-D1-26)."""

    async def test_19_methods_guards_history_reparent_and_diff(self) -> None:
        p1 = await ehs.HostPrompts.insert_new_prompt(
            "u1",
            {
                "id": "p1",
                "command": "/alpha",
                "name": "Alpha Prompt",
                "content": "line 1\nline 2",
                "tags": ["dev", "python"],
                "access_grants": [{"principal_type": "user", "principal_id": "u2", "permission": "read"}],
            },
        )
        p2 = await ehs.HostPrompts.insert_new_prompt(
            "u2",
            {"id": "p2", "command": "/beta", "name": "Beta Prompt", "content": "other", "tags": ["ops"]},
        )
        self.assertIsNotNone(p1)
        self.assertIsNotNone(p2)
        self.assertIsNotNone(p1.version_id)
        v1 = p1.version_id

        # Commande dupliquée rejetée
        self.assertIsNone(await ehs.HostPrompts.insert_new_prompt("u1", {"command": "/alpha", "name": "Dup", "content": "x"}))

        self.assertEqual((await ehs.HostPrompts.get_prompt_by_id("p1")).id, "p1")
        self.assertEqual((await ehs.HostPrompts.get_prompt_by_command("/alpha")).id, "p1")
        self.assertEqual(len(await ehs.HostPrompts.get_prompts()), 2)
        p_u2_read = await ehs.HostPrompts.get_prompts_by_user_id("u2", "read")
        self.assertEqual({x.id for x in p_u2_read}, {"p1", "p2"})

        # search_prompts
        s_created = await ehs.HostPrompts.search_prompts("u1", filter={"view_option": "created", "tag": "python"})
        self.assertEqual(s_created.total, 1)
        self.assertEqual(s_created.items[0].id, "p1")
        s_shared = await ehs.HostPrompts.search_prompts("u2", filter={"view_option": "shared", "query": "Alpha"})
        self.assertEqual(s_shared.total, 1)
        self.assertEqual(s_shared.items[0].id, "p1")

        # update_prompt_by_command -> crée v2
        p1_v2 = await ehs.HostPrompts.update_prompt_by_command("/alpha", {"content": "line 1\nline 2 modified"}, "u1")
        v2 = p1_v2.version_id
        self.assertNotEqual(v2, v1)

        # update_prompt_by_id is_production=False -> crée snapshot sans écraser production
        p1_draft = await ehs.HostPrompts.update_prompt_by_id("p1", {"content": "draft content", "is_production": False}, "u1")
        self.assertEqual(p1_draft.version_id, v2)
        self.assertEqual(p1_draft.content, "line 1\nline 2 modified")
        hist_all = await ehs.HostPrompts.get_history_by_prompt_id("p1", page=1, limit=10)
        self.assertEqual(len(hist_all), 3)

        # update_prompt_metadata ne crée pas de snapshot
        p1_meta = await ehs.HostPrompts.update_prompt_metadata("p1", "Alpha Renamed", "/alpha", tags=["dev"])
        self.assertEqual(p1_meta.name, "Alpha Renamed")
        self.assertEqual(len(await ehs.HostPrompts.get_history_by_prompt_id("p1", page=1, limit=10)), 3)
        self.assertEqual(await ehs.HostPrompts.get_tags(), ["dev", "ops"])
        self.assertEqual(await ehs.HostPrompts.get_tags_by_user_id("u1"), ["dev"])

        # Garde anti-restauration inter-prompts
        self.assertIsNone(await ehs.HostPrompts.update_prompt_version("p1", p2.version_id))

        # Restauration valide v1 (restaure aussi les tags initiaux ['dev', 'python'])
        p1_rest = await ehs.HostPrompts.update_prompt_version("p1", v1)
        self.assertEqual(p1_rest.version_id, v1)
        self.assertEqual(p1_rest.content, "line 1\nline 2")

        # toggle_prompt_active
        self.assertFalse((await ehs.HostPrompts.toggle_prompt_active("p1")).is_active)

        # Tags après restauration du snapshot v1
        self.assertEqual(await ehs.HostPrompts.get_tags(), ["dev", "ops", "python"])
        self.assertEqual(await ehs.HostPrompts.get_tags_by_user_id("u1"), ["dev", "python"])

        # Garde delete_history_entry : protection version active + inter-prompts + reparentage
        self.assertFalse(await ehs.HostPrompts.delete_history_entry("p1", v1))
        self.assertFalse(await ehs.HostPrompts.delete_history_entry("p1", p2.version_id))
        p1_v3 = await ehs.HostPrompts.update_prompt_by_id("p1", {"content": "v3", "is_production": True}, "u1")
        v3 = p1_v3.version_id
        # v1 -> v3, supprimons v2 (entre v1 et draft), puis créons v4 pour tester reparentage
        p1_v4 = await ehs.HostPrompts.update_prompt_by_id("p1", {"content": "v4", "is_production": True}, "u1")
        v4 = p1_v4.version_id
        self.assertTrue(await ehs.HostPrompts.delete_history_entry("p1", v3))
        e_v4 = await ehs.HostPrompts.get_history_entry_by_id(v4)
        self.assertEqual(e_v4.parent_id, v1)

        # compute_diff
        diff_res = ehs.HostPrompts.compute_diff(
            {"name": "A", "content": "a\nb\n", "tags": ["t1"]},
            {"name": "B", "content": "a\nc\n", "tags": ["t2"]},
        )
        self.assertIn("-b", diff_res["diff"])
        self.assertIn("+c", diff_res["diff"])
        self.assertIn("name", diff_res["changed_fields"])
        self.assertFalse(diff_res["truncated"])

        # troncature diff > 5000 lignes
        big_a = "\n".join(f"old_{i}" for i in range(6000))
        big_b = "\n".join(f"new_{i}" for i in range(6000))
        big_diff = ehs.HostPrompts.compute_diff({"content": big_a}, {"content": big_b})
        self.assertTrue(big_diff["truncated"])
        self.assertLessEqual(len(big_diff["diff"].splitlines()), 5000)

        self.assertTrue(await ehs.HostPrompts.delete_prompt_by_command("/beta"))
        self.assertTrue(await ehs.HostPrompts.delete_prompt_by_id("p1"))


class TestV7HostNotifications(_HostStoreTestBase):
    """Groupe 12 : HostNotifications (F-D1-27)."""

    async def test_insert_dedup_cursor_acl_open_inbox_and_v6_comment_read(self) -> None:
        now = int(time.time())
        await ehs.HostUsers.insert_new_user("u1", "Alice", "a@example.test", role="user")
        await ehs.HostUsers.insert_new_user("u2", "Bob", "b@example.test", role="user")

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES ('ch1', 'u1', 'Salon', '{}', ?, ?)", (now, now))
            conn.execute("INSERT INTO calendar (id, user_id, name, created_at, updated_at) VALUES ('cal1', 'u1', 'Cal', ?, ?)", (now, now))
            conn.execute("INSERT INTO calendar_event (id, calendar_id, user_id, title, start_at, is_cancelled, created_at, updated_at) VALUES ('ev_ok', 'cal1', 'u1', 'OK', ?, 0, ?, ?)", (now, now, now))
            conn.execute("INSERT INTO calendar_event (id, calendar_id, user_id, title, start_at, is_cancelled, created_at, updated_at) VALUES ('ev_cancel', 'cal1', 'u1', 'Cancel', ?, 1, ?, ?)", (now, now, now))
            conn.execute("INSERT INTO access_grant (id, resource_type, resource_id, principal_type, principal_id, permission, created_at) VALUES ('g_ch', 'echo_channel', 'ch1', 'user', 'u2', 'read', ?)", (now,))
            conn.commit()

        # Validation event_key & notifications.enable=False
        with self.assertRaises(ValueError):
            await ehs.HostNotifications.insert_notifications(recipients={"u2": "system.announcement"}, event_key="")
        with self.assertRaises(ValueError):
            await ehs.HostNotifications.insert_notifications(recipients={"u2": "system.announcement"}, event_key="x" * 513)

        ehs.HostConfig.configure(defaults={"notifications.enable": False}, enable_persistent=False)
        self.assertEqual(
            await ehs.HostNotifications.insert_notifications(recipients={"u2": "system.announcement"}, event_key="disabled"),
            set(),
        )
        ehs.HostConfig.configure(defaults={"notifications.enable": True}, enable_persistent=False)

        # channel.mentioned : exclusion actor_id u1 + déduplication event_key
        ins = await ehs.HostNotifications.insert_notifications(
            recipients={"u1": "channel.mentioned", "u2": "channel.mentioned"},
            event_key="ch1:m1",
            actor_id="u1",
            resource_type="echo_channel",
            resource_id="ch1",
            data={"title": "Mention", "preview": "x" * 400},
        )
        self.assertEqual(ins, {"u2"})
        ins_dup = await ehs.HostNotifications.insert_notifications(
            recipients={"u2": "channel.mentioned"},
            event_key="ch1:m1",
            actor_id="u1",
            resource_type="echo_channel",
            resource_id="ch1",
        )
        self.assertEqual(ins_dup, set())

        # Calendar alert : event annulé filtré à la lecture
        await ehs.HostNotifications.insert_notifications(
            recipients={"u1": "calendar.alert"},
            event_key="cal:cancel",
            resource_type="calendar",
            resource_id="cal1",
            object_type="calendar_event",
            object_id="ev_cancel",
            data={"title": "Cancelled"},
        )
        await ehs.HostNotifications.insert_notifications(
            recipients={"u1": "calendar.alert"},
            event_key="cal:ok",
            resource_type="calendar",
            resource_id="cal1",
            object_type="calendar_event",
            object_id="ev_ok",
            data={"title": "Active"},
        )
        inbox_u1 = await ehs.HostNotifications.list_inbox("u1")
        self.assertEqual([i["event_key"] for i in inbox_u1["items"]], ["cal:ok"])

        # Pagination déterministe avec égalité exacte de created_at_ns
        same_ts = time.time_ns()
        nid_a = str(uuid.UUID(int=1))
        nid_b = str(uuid.UUID(int=2))
        nid_c = str(uuid.UUID(int=3))
        with closing(sqlite3.connect(self.db_path)) as conn:
            for nid, ek in ((nid_a, "eq:1"), (nid_b, "eq:2"), (nid_c, "eq:3")):
                conn.execute(
                    "INSERT INTO notification (id, user_id, event_type, event_key, actor_type, data, created_at, updated_at) "
                    "VALUES (?, 'u2', 'system.announcement', ?, 'system', ?, ?, ?)",
                    (nid, ek, json.dumps({"title": ek}), same_ts, same_ts),
                )
            # Tolérance lecture seule V6 comment.created (EBKP1)
            conn.execute(
                "INSERT INTO notification (id, user_id, event_type, event_key, actor_type, data, created_at, updated_at) "
                "VALUES (?, 'u2', 'comment.created', 'v6:cm1', 'system', '{}', ?, ?)",
                (str(uuid.UUID(int=4)), same_ts - 100, same_ts - 100),
            )
            conn.commit()

        with self.assertRaises(ValueError):
            await ehs.HostNotifications.list_inbox("u2", cursor="bad-cursor")

        page1 = await ehs.HostNotifications.list_inbox("u2", limit=2)
        self.assertEqual(len(page1["items"]), 2)
        self.assertIsNotNone(page1["next_cursor"])
        self.assertIsInstance(page1["items"][0]["created_at"], str)

        page2 = await ehs.HostNotifications.list_inbox("u2", cursor=page1["next_cursor"], limit=10)
        all_ids = [i["id"] for i in page1["items"]] + [i["id"] for i in page2["items"]]
        self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertIn("v6:cm1", [i["event_key"] for i in page2["items"]])

        # Troncature preview 300 chars + hydratation acteur
        ch_item = next(i for i in (page1["items"] + page2["items"]) if i["event_key"] == "ch1:m1")
        self.assertEqual(len(ch_item["preview"]), 300)
        self.assertEqual(ch_item["actor"], {"id": "u1", "name": "Alice"})

        # count_unseen & open_inbox
        unseen_before = await ehs.HostNotifications.count_unseen("u2")
        self.assertEqual(unseen_before, 5)
        opened = await ehs.HostNotifications.open_inbox("u2", limit=10)
        self.assertEqual(opened["acknowledged_count"], 5)
        self.assertEqual(opened["count"], 0)
        self.assertTrue(all(item["is_new"] for item in opened["items"]))

        # mark_read, update_notifications_read_at_by_resource_id, delete, clear, purge
        marked = await ehs.HostNotifications.mark_read(nid_a, "u2")
        self.assertIsNotNone(marked["read_at"])
        self.assertTrue(
            await ehs.HostNotifications.update_notifications_read_at_by_resource_id(
                user_id="u2",
                resource_type="echo_channel",
                resource_id="ch1",
            )
        )
        del_res = await ehs.HostNotifications.delete_notification(nid_b, "u2")
        self.assertTrue(del_res["ok"])
        self.assertEqual(del_res["id"], nid_b)

        impacted = await ehs.HostNotifications.delete_notifications(
            resource_type="calendar",
            resource_ids=["cal1"],
        )
        self.assertEqual(impacted, {"u1"})

        cleared = await ehs.HostNotifications.clear_inbox("u2")
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["count"], 0)

        await ehs.HostNotifications.insert_notifications(
            recipients={"u1": "system.announcement"},
            event_key="final:1",
        )
        await ehs.HostNotifications.delete_user_notifications("u1")
        self.assertEqual((await ehs.HostNotifications.list_inbox("u1"))["items"], [])


class TestV7DeferredChecksAndTags(_HostStoreTestBase):
    """Groupe 13 : F-D1-03 (resolve_static_dir non basculé) & F-D1-17 (HostTags)."""

    async def test_resolve_static_dir_fallback_and_host_tags(self) -> None:
        saved_static = ehs.HostRuntime._static_dir
        try:
            ehs.HostRuntime._static_dir = None
            static_path = ehs.resolve_static_dir().as_posix()
            self.assertEqual(static_path, "/app/backend/echo_server/static")
        finally:
            ehs.HostRuntime._static_dir = saved_static

        await ehs.HostUsers.insert_new_user("u1", "Tag User", "tag@example.test", role="user")
        created_ids = await ehs.HostTags.ensure_tags_exist(["echo-v7"], "u1")
        self.assertEqual(created_ids, ["echo-v7"])
        tags = await ehs.HostTags.get_tags_by_user_id("u1")
        self.assertEqual([x.name for x in tags], ["echo-v7"])


if __name__ == "__main__":
    unittest.main()
