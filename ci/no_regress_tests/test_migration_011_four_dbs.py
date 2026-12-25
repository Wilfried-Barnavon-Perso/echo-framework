# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests exhaustifs du Lot 2 — Schéma SQLite v4 (4 bases), AEAD moteur, migration 011, routage, clone/resume/GC."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cryptography.exceptions import InvalidTag

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_constants  # noqa: E402
import echo_crypto  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_migrations  # noqa: E402
import echo_paths  # noqa: E402
import echo_session_clone  # noqa: E402
import echo_session_gc  # noqa: E402
import echo_state_manager  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import EchoEngineRouter, get_engine_spec  # noqa: E402
from engines.engine_db import (  # noqa: E402
    EngineDbStore,
    _VERIFIED_ENGINE_DBS,
    get_session_engine_db_path,
    get_user_engine_db_path,
)

_ISOLATION_GUARD = ModuleIsolationGuard()
_MIGRATION_011_ID = "011_multi_engine_and_four_dbs"
_TEST_VAULT_KEY = "unit-test-vault-master-key-lot2-32bytes!!"


from _test_stubs import encrypt_legacy_auth_data as _encrypt_legacy_auth_data  # noqa: E402


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _create_v3_identity_db(db_path: Path) -> None:
    """Construit une base identity.db legacy v3 avec auth_data et sans engine_credentials/user_model_bindings."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            """
            CREATE TABLE auth_data (
                key TEXT PRIMARY KEY NOT NULL,
                value TEXT,
                updated_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        for tname in ("identity_vault", "echo_settings", "echo_resources", "desktop_devices"):
            spec = echo_db_schema.IDENTITY_TABLES[tname]
            conn.execute(spec.create_sql())
            for idx_sql in spec.index_sql():
                conn.execute(idx_sql)
        conn.execute("PRAGMA user_version = 3")
        conn.commit()


def _create_v3_session_db(db_path: Path) -> None:
    """Construit une base session.db legacy v3 avec call_bridge et cognitive_threads.thought_signature."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        for tname in ("message_shadows", "rag_index_state", "echo_resources", "echo_settings"):
            spec = echo_db_schema.SESSION_TABLES[tname]
            conn.execute(spec.create_sql())
            for idx_sql in spec.index_sql():
                conn.execute(idx_sql)
        conn.execute(
            """
            CREATE TABLE call_bridge (
                call_id TEXT PRIMARY KEY NOT NULL,
                signature TEXT,
                function_name TEXT,
                args_json TEXT,
                message_id TEXT,
                timestamp INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE cognitive_threads (
                sub_sid TEXT NOT NULL,
                step_index INTEGER NOT NULL,
                role_id TEXT,
                role TEXT,
                content_json TEXT,
                thought_signature TEXT,
                updated_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (sub_sid, step_index)
            )
            """
        )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()


def _scan_sqlite_for_substring(db_path: Path, needle: str) -> list[tuple[str, str, str]]:
    """Parcourt exhaustivement toutes les tables/lignes texte d'une base SQLite à la recherche de needle."""
    hits: list[tuple[str, str, str]] = []
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for tbl in tables:
            cols = [c[1] for c in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
            for row in conn.execute(f'SELECT * FROM "{tbl}"').fetchall():
                for col_name, val in zip(cols, row):
                    if isinstance(val, (str, bytes)):
                        text = val.decode("utf-8", errors="replace") if isinstance(val, bytes) else val
                        if needle in text:
                            hits.append((tbl, col_name, text))
    return hits


def _list_engine_dbs(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return sorted(
        entry for entry in os.listdir(directory)
        if echo_db_schema.ENGINE_DB_FILENAME_RE.fullmatch(entry)
    )


class _IsolatedEnvMixin(unittest.TestCase):
    """Isole un répertoire data temporaire, les variables d'environnement et les caches vérifiés."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.users_root = self.data_dir / "users"
        self.users_root.mkdir(parents=True, exist_ok=True)
        self.webui_db = self.data_dir / "webui.db"

        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "ECHO_VAULT_ENCRYPTION_KEY": _TEST_VAULT_KEY,
                "ECHO_DATA_DIR": str(self.data_dir),
                "DATA_DIR": str(self.data_dir),
                "ECHO_USERS_ROOT": str(self.users_root),
            },
            clear=False,
        )
        self._env_patch.start()

        self._path_patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", str(self.users_root)),
            mock.patch.object(echo_constants, "ECHO_BASE_DATA_DIR", str(self.data_dir)),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", str(self.users_root)),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", str(self.users_root)),
            mock.patch.object(echo_db_schema, "ECHO_BASE_DATA_DIR", str(self.data_dir)),
            mock.patch.object(echo_session_gc, "ECHO_USERS_ROOT", str(self.users_root)),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", str(self.users_root)),
        ]
        for p in self._path_patches:
            p.start()

        echo_crypto._SCOPED_KEY_CACHE.clear()
        EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        _VERIFIED_ENGINE_DBS.clear()

    def tearDown(self) -> None:
        echo_crypto._SCOPED_KEY_CACHE.clear()
        EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        _VERIFIED_ENGINE_DBS.clear()
        for p in reversed(self._path_patches):
            p.stop()
        self._env_patch.stop()
        self._tmp.cleanup()
        super().tearDown()


class TestMigration011FourDbs(_IsolatedEnvMixin):
    """Couvre les scénarios T1 à T10 du Lot 2."""

    def test_t1_fresh_v4_creation_and_ddl_parity(self) -> None:
        """T1 : Création à neuf v4 (4 DBs) et parité DDL stricte EngineDbStore <-> echo_db_schema."""
        uid = "u_t1"
        cid = "c_t1"
        id_path = self.users_root / uid / "identity.db"
        sess_path = self.users_root / uid / "chats" / cid / "session.db"

        res_id = echo_db_schema.ensure_db(str(id_path), echo_db_schema.DB_KIND_IDENTITY)
        res_sess = echo_db_schema.ensure_db(str(sess_path), echo_db_schema.DB_KIND_SESSION)
        self.assertEqual(res_id["status"], "created")
        self.assertEqual(res_sess["status"], "created")

        for dbp in (id_path, sess_path):
            with contextlib.closing(sqlite3.connect(str(dbp))) as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)

        self.assertEqual(
            echo_db_schema.ensure_db(str(id_path), echo_db_schema.DB_KIND_IDENTITY)["status"],
            "up_to_date",
        )
        self.assertEqual(
            echo_db_schema.ensure_db(str(sess_path), echo_db_schema.DB_KIND_SESSION)["status"],
            "up_to_date",
        )

        # Création via EngineDbStore puis validation sans rebuild par echo_db_schema.ensure_db
        spec = get_engine_spec("gemini-codeassist")
        store = EngineDbStore(spec, users_root=str(self.users_root))
        store.set_kv(uid, "test_k", "test_v")
        store.save_turn_continuity(uid, cid, "m1", {"msgs": [{"part_sigs": {"0": "s1"}}]})

        eng_user_path = get_user_engine_db_path(uid, "gemini-codeassist", str(self.users_root))
        eng_sess_path = get_session_engine_db_path(uid, cid, "gemini-codeassist", str(self.users_root))
        self.assertIsNotNone(eng_sess_path)
        assert eng_sess_path is not None

        res_eu = echo_db_schema.ensure_db(eng_user_path, echo_db_schema.DB_KIND_ENGINE_USER)
        res_es = echo_db_schema.ensure_db(eng_sess_path, echo_db_schema.DB_KIND_ENGINE_SESSION)
        self.assertEqual(res_eu["status"], "up_to_date")
        self.assertEqual(res_eu["actions"], [])
        self.assertEqual(res_es["status"], "up_to_date")
        self.assertEqual(res_es["actions"], [])

    def test_t2_aead_engine_credentials_fail_closed(self) -> None:
        """T2 : Chiffrement AEAD engine_credentials (AAD uid:engine_id) et rejet si transplanté."""
        uid_a = "user_a"
        uid_b = "user_b"
        secret_payload = {"api_key_primary": "AIzaSySecretKey123"}
        enc = echo_crypto.encrypt_engine_credentials(
            json.dumps(secret_payload), uid_a, "gemini-aistudio"
        )
        self.assertTrue(echo_crypto.is_encrypted_payload(enc))

        # Lecture nominale
        plain = echo_crypto.decrypt_engine_credentials(enc, uid_a, "gemini-aistudio")
        self.assertEqual(json.loads(plain), secret_payload)

        # Transplantation vers autre uid ou autre engine_id -> Fail-Closed (InvalidTag)
        with self.assertRaises(InvalidTag):
            echo_crypto.decrypt_engine_credentials(enc, uid_b, "gemini-aistudio")
        with self.assertRaises(InvalidTag):
            echo_crypto.decrypt_engine_credentials(enc, uid_a, "gemini-codeassist")

        # Vérification via EchoStateManager
        mgr_a = EchoStateManager(user_id=uid_a, db_root_dir=str(self.users_root))
        mgr_a.save_engine_credentials("gemini-aistudio", "api_key", secret_payload, enabled=True)
        loaded = mgr_a.get_engine_credentials("gemini-aistudio")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["credentials"], secret_payload)
        self.assertTrue(loaded["enabled"])

        # Transplantation brute en SQL vers user_b -> rejet Fail-Closed (retourne None)
        mgr_b = EchoStateManager(user_id=uid_b, db_root_dir=str(self.users_root))
        echo_db_schema.ensure_db(mgr_b.identity_db_path, echo_db_schema.DB_KIND_IDENTITY)
        with contextlib.closing(sqlite3.connect(mgr_a.identity_db_path)) as conn_a:
            raw_enc = conn_a.execute(
                "SELECT credentials_enc FROM engine_credentials WHERE engine_id = 'gemini-aistudio'"
            ).fetchone()[0]
        with contextlib.closing(sqlite3.connect(mgr_b.identity_db_path)) as conn_b:
            conn_b.execute(
                "INSERT INTO engine_credentials (engine_id, auth_mode, credentials_enc, enabled, updated_at) "
                "VALUES ('gemini-aistudio', 'api_key', ?, 1, 1000)",
                (raw_enc,),
            )
            conn_b.commit()
        self.assertIsNone(mgr_b.get_engine_credentials("gemini-aistudio"))

    def test_t3_migrate_identity_v3_to_v4(self) -> None:
        """T3 : Migration identity.db v3 -> v5 (canonisation engine_credentials, engine_kv, DROP auth_data)."""
        uid = "u_t3"
        id_path = self.users_root / uid / "identity.db"
        _create_v3_identity_db(id_path)

        enc_rt = _encrypt_legacy_auth_data("rt_secret_token", uid, "google_oauth2_refresh_token")
        enc_at = _encrypt_legacy_auth_data("at_secret_token", uid, "google_oauth2_access_token")
        enc_ak = _encrypt_legacy_auth_data("AIzaPrimary", uid, "google_api_key")

        with contextlib.closing(sqlite3.connect(str(id_path))) as conn:
            conn.executemany(
                "INSERT INTO auth_data (key, value, updated_at) VALUES (?, ?, ?)",
                [
                    ("google_oauth2_refresh_token", enc_rt, 100),
                    ("google_oauth2_access_token", enc_at, 100),
                    ("google_oauth2_last_refresh", "1700000000", 100),
                    ("google_project_id", "proj-echo-1", 100),
                    ("google_user_email", "alice@example.test", 100),
                    ("google_api_key", enc_ak, 100),
                    ("google_quota_summary", json.dumps({"remaining": 0.8}), 100),
                    ("google_quota_by_model", json.dumps({"gemini": 0.7}), 100),
                    ("google_quota_fraction", "0.8", 100),
                    ("google_quota_reset", "1700003600", 100),
                ],
            )
            conn.executemany(
                "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                [
                    ("agy_endpoint_lock_0", "1700009999", 100),
                    ("agy_endpoint_lock_1", "1700008888", 100),
                    ("agy_active_endpoint", "2", 100),
                    ("api_service_tier", "priority", 100),
                ],
            )
            conn.commit()

        res = echo_db_schema.ensure_db(str(id_path), echo_db_schema.DB_KIND_IDENTITY)
        self.assertEqual(res["status"], "migrated")

        with contextlib.closing(sqlite3.connect(str(id_path))) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)

            # Table legacy auth_data supprimée en v5
            has_auth_data = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_data'"
            ).fetchone()
            self.assertIsNone(has_auth_data)
            rem_locks = conn.execute(
                "SELECT key FROM echo_settings WHERE key LIKE 'agy_endpoint_lock%' OR key = 'agy_active_endpoint'"
            ).fetchall()
            self.assertEqual(rem_locks, [])

            # engine_credentials peuplé (pkce_ssh/secret_slots) & déchiffrable
            creds_rows = {
                eid: (mode, enc)
                for eid, mode, enc in conn.execute(
                    "SELECT engine_id, auth_mode, credentials_enc FROM engine_credentials"
                ).fetchall()
            }
            self.assertIn("gemini-codeassist", creds_rows)
            self.assertIn("gemini-aistudio", creds_rows)
            self.assertEqual(creds_rows["gemini-codeassist"][0], "pkce_ssh")
            self.assertEqual(creds_rows["gemini-aistudio"][0], "secret_slots")
            ca_plain = json.loads(
                echo_crypto.decrypt_engine_credentials(creds_rows["gemini-codeassist"][1], uid, "gemini-codeassist")
            )
            self.assertEqual(ca_plain["refresh_token"], "rt_secret_token")
            self.assertNotIn("access_token", ca_plain)
            self.assertEqual(ca_plain["project_id"], "proj-echo-1")
            self.assertEqual(ca_plain["user_email"], "alice@example.test")
            as_plain = json.loads(
                echo_crypto.decrypt_engine_credentials(creds_rows["gemini-aistudio"][1], uid, "gemini-aistudio")
            )
            self.assertEqual(as_plain["primary_api_key"], "AIzaPrimary")

            # user_model_bindings['CHAT_ENGINE']
            b_row = conn.execute(
                "SELECT engine_id, options_json FROM user_model_bindings WHERE role_key = 'CHAT_ENGINE'"
            ).fetchone()
            self.assertIsNotNone(b_row)
            assert b_row is not None
            self.assertEqual(b_row[0], "gemini-codeassist")
            self.assertEqual(json.loads(b_row[1]).get("service_tier"), "priority")

        # engine-gemini-codeassist.db::engine_kv (sans refresh_token)
        eng_path = self.users_root / uid / "engine-gemini-codeassist.db"
        self.assertTrue(eng_path.is_file())
        with contextlib.closing(sqlite3.connect(str(eng_path))) as econn:
            kv = dict(econn.execute("SELECT key, value FROM engine_kv").fetchall())
        self.assertNotIn("oauth_refresh_token", kv)
        self.assertEqual(kv["oauth_access_token"], "at_secret_token")
        self.assertEqual(kv["project_id"], "proj-echo-1")
        q_cache = json.loads(kv["quota_cache_json"])
        self.assertEqual(q_cache["summary"], {"remaining": 0.8})
        self.assertEqual(q_cache["by_model"], {"gemini": 0.7})

    def test_t4_migrate_session_v3_dry_run_is_non_destructive(self) -> None:
        """T4 : Migration session.db v3 -> v4 en dry_run=True vérifie le round-trip sans muter le disque."""
        uid = "u_t4"
        cid = "c_t4"
        sess_dir = self.users_root / uid / "chats" / cid
        sess_path = sess_dir / "session.db"
        _create_v3_session_db(sess_path)

        shadow_payload = [
            {
                "role": "model",
                "parts": [
                    {"functionCall": {"id": "call_dry_1", "name": "read_file", "args": {"p": "a.py"}}, "thoughtSignature": "sig_dry_fc"},
                ],
            },
            {
                "role": "user",
                "parts": [{"functionResponse": {"id": "call_dry_1", "name": "read_file", "response": {"ok": True}}}],
            },
            {
                "role": "model",
                "parts": [{"text": "Done", "thoughtSignature": "sig_dry_txt"}],
            },
        ]
        with contextlib.closing(sqlite3.connect(str(sess_path))) as conn:
            conn.execute(
                "INSERT INTO message_shadows (message_id, parent_id, role, full_parts_json, model_id, updated_at) "
                "VALUES ('m_dry', NULL, 'assistant', ?, 'MODEL_ZEPHYR', 1000)",
                (json.dumps(shadow_payload),),
            )
            conn.execute(
                "INSERT INTO call_bridge (call_id, signature, function_name, args_json, message_id, timestamp) "
                "VALUES ('call_dry_1', 'sig_cb_dry', 'read_file', '{\"p\":\"a.py\"}', 'm_dry', 1000)"
            )
            conn.execute(
                "INSERT INTO cognitive_threads (sub_sid, step_index, role_id, role, content_json, thought_signature, updated_at) "
                "VALUES ('sub_dry', 0, 'MODEL_HEPHAESTUS', 'model', ?, 'sig_th_dry', 1000)",
                (json.dumps([{"text": "step 0"}]),),
            )
            conn.commit()

        res = echo_db_schema.ensure_db(str(sess_path), echo_db_schema.DB_KIND_SESSION, dry_run=True)
        self.assertEqual(res["status"], "migrated")
        rt_actions = [a for a in res["actions"] if isinstance(a, str) and a.startswith("roundtrip_verified:")]
        self.assertTrue(rt_actions, f"Action roundtrip_verified absente : {res['actions']}")
        rt_count = int(rt_actions[0].split(":", 1)[1])
        self.assertGreater(rt_count, 0)

        with contextlib.closing(sqlite3.connect(str(sess_path))) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
            sig = conn.execute(
                "SELECT signature FROM call_bridge WHERE call_id = 'call_dry_1'"
            ).fetchone()[0]
            self.assertEqual(sig, "sig_cb_dry")
        self.assertEqual(_list_engine_dbs(sess_dir), [])

    def test_t5_migrate_session_v3_apply_bit_perfect_and_zero_signatures(self) -> None:
        """T5 : Migration session.db v3 -> v4 réelle : égalité bit-perfect et 0 thoughtSignature dans session.db."""
        uid = "u_t5"
        cid = "c_t5"
        sess_dir = self.users_root / uid / "chats" / cid
        sess_path = sess_dir / "session.db"
        _create_v3_session_db(sess_path)

        original_shadow = [
            {
                "role": "model",
                "parts": [
                    {"text": "Let me inspect."},
                    {
                        "functionCall": {"id": "call_5a", "name": "lookup", "args": {"q": "echo"}},
                        "thoughtSignature": "sig_fc_5a",
                    },
                ],
            },
            {
                "role": "user",
                "parts": [
                    {"functionResponse": {"id": "call_5a", "name": "lookup", "response": {"hits": 2}}}
                ],
            },
            {
                "role": "model",
                "parts": [
                    {"text": "Final answer.", "thoughtSignature": "sig_final_5b"},
                ],
            },
        ]
        original_thread_parts = [
            {"text": "Image step 1"},
            {"inlineData": {"mimeType": "image/png", "data": "AAAA"}, "thoughtSignature": "sig_2"},
        ]
        expected_thread_parts = copy.deepcopy(original_thread_parts)
        expected_thread_parts[0]["thoughtSignature"] = "sig_1"

        with contextlib.closing(sqlite3.connect(str(sess_path))) as conn:
            conn.execute(
                "INSERT INTO message_shadows (message_id, parent_id, role, full_parts_json, model_id, updated_at) "
                "VALUES ('m_5', NULL, 'assistant', ?, 'MODEL_APOLLO', 2000)",
                (json.dumps(original_shadow),),
            )
            conn.execute(
                "INSERT INTO call_bridge (call_id, signature, function_name, args_json, message_id, timestamp) "
                "VALUES ('call_5a', 'sig_cb_5a', 'lookup', '{\"q\":\"echo\"}', 'm_5', 2000)"
            )
            conn.execute(
                "INSERT INTO cognitive_threads (sub_sid, step_index, role_id, role, content_json, thought_signature, updated_at) "
                "VALUES ('sub_nb3', 0, 'MODEL_HEPHAESTUS', 'model', ?, 'sig_1', 2000)",
                (json.dumps(original_thread_parts),),
            )
            conn.commit()

        res = echo_db_schema.ensure_db(str(sess_path), echo_db_schema.DB_KIND_SESSION, dry_run=False)
        self.assertEqual(res["status"], "migrated")

        # Inspection SQL brute de session.db
        hits = _scan_sqlite_for_substring(sess_path, "thoughtSignature")
        self.assertEqual(hits, [], f"thoughtSignature résiduelle dans session.db : {hits}")

        with contextlib.closing(sqlite3.connect(str(sess_path))) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            self.assertNotIn("call_bridge", tables)
            self.assertIn("tool_calls", tables)
            tc_row = conn.execute(
                "SELECT call_id, message_id, function_name FROM tool_calls WHERE call_id = 'call_5a'"
            ).fetchone()
            self.assertEqual(tc_row, ("call_5a", "m_5", "lookup"))
            ct_cols = {c[1] for c in conn.execute("PRAGMA table_info(cognitive_threads)").fetchall()}
            self.assertNotIn("thought_signature", ct_cols)
            eng_row = conn.execute(
                "SELECT value FROM echo_settings WHERE key = 'engine_id'"
            ).fetchone()
            self.assertIsNotNone(eng_row)
            assert eng_row is not None
            engine_id = eng_row[0]
            self.assertTrue(engine_id.startswith("gemini-"))

        # Vérification des 3 tables de continuité dans engine-gemini-*.db
        eng_path = sess_dir / f"engine-{engine_id}.db"
        self.assertTrue(eng_path.is_file())
        with contextlib.closing(sqlite3.connect(str(eng_path))) as econn:
            self.assertGreaterEqual(econn.execute("SELECT COUNT(*) FROM turn_continuity").fetchone()[0], 1)
            self.assertGreaterEqual(econn.execute("SELECT COUNT(*) FROM call_continuity").fetchone()[0], 1)
            self.assertGreaterEqual(econn.execute("SELECT COUNT(*) FROM thread_continuity").fetchone()[0], 1)
            cc_row = econn.execute(
                "SELECT state_json FROM call_continuity WHERE call_id = 'call_5a'"
            ).fetchone()
            self.assertIsNotNone(cc_row)
            assert cc_row is not None
            self.assertEqual(json.loads(cc_row[0]).get("primary_sig"), "sig_cb_5a")

        # Relecture bit-perfect via EchoStateManager
        mgr = EchoStateManager(user_id=uid, chat_id=cid, db_root_dir=str(self.users_root))
        self.assertEqual(mgr.get_message_shadow("m_5"), original_shadow)
        th = mgr.get_thread_history("sub_nb3")
        self.assertEqual(len(th), 1)
        self.assertEqual(th[0]["parts"], expected_thread_parts)
        tc = mgr.get_tool_call("call_5a")
        self.assertIsNotNone(tc)
        assert tc is not None
        self.assertEqual(tc["name"], "lookup")
        self.assertEqual(tc["args"], {"q": "echo"})

    def test_t6_router_engine_sealing_and_manual_switch(self) -> None:
        """T6 : Scellement engine_id sur ROLE_CHAT, indépendance MODEL_PEITHO et bascule vers gemini-aistudio."""
        uid = "u_t6"
        cid = "c_t6"
        id_mgr = EchoStateManager(user_id=uid, db_root_dir=str(self.users_root))
        id_mgr.save_user_model_binding("CHAT_ENGINE", "gemini-codeassist")

        sess_mgr = EchoStateManager(user_id=uid, chat_id=cid, db_root_dir=str(self.users_root))
        shadow_msgs = [
            {"role": "model", "parts": [{"text": "Hello", "thoughtSignature": "sig_ca_only"}]}
        ]
        sess_mgr.save_message_shadow("m_6", cid, "assistant", shadow_msgs, updated_at=3000, model_id="MODEL_ZEPHYR")
        sess_mgr.save_thread_step(
            "sub_6",
            cid,
            "MODEL_HEPHAESTUS",
            0,
            "model",
            [{"text": "Draft", "thoughtSignature": "sig_ca_thread"}],
        )

        # Même si le binding utilisateur change vers gemini-aistudio, la session scellée garde gemini-codeassist
        id_mgr.save_user_model_binding("CHAT_ENGINE", "gemini-aistudio")
        router = EchoEngineRouter()
        for chat_key in ("MODEL_ZEPHYR", "MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA"):
            engine, _, _ = router.resolve_binding(uid, chat_key, chat_id=cid, users_root=str(self.users_root))
            self.assertEqual(engine.spec.engine_id, "gemini-codeassist")

        # Indépendance des rôles fonctionnels : MODEL_PEITHO -> microsoft-edgetts, aucune DB créée
        tts_engine, _, _ = router.resolve_binding(uid, "MODEL_PEITHO", chat_id=cid, users_root=str(self.users_root))
        self.assertEqual(tts_engine.spec.engine_id, "microsoft-edgetts")
        sess_dir = self.users_root / uid / "chats" / cid
        self.assertNotIn("engine-microsoft-edgetts.db", _list_engine_dbs(sess_dir))
        self.assertNotIn("engine-microsoft-edgetts.db", _list_engine_dbs(self.users_root / uid))

        # Relecture avant bascule : signature présente
        self.assertEqual(sess_mgr.get_message_shadow("m_6"), shadow_msgs)

        # Bascule manuelle vers gemini-aistudio : historique livré purgé de toute signature de l'ancien moteur
        sess_mgr.set_session_engine_id("gemini-aistudio")
        switched_engine, _, _ = router.resolve_binding(uid, "MODEL_ZEPHYR", chat_id=cid, users_root=str(self.users_root))
        self.assertEqual(switched_engine.spec.engine_id, "gemini-aistudio")

        switched_shadow = sess_mgr.get_message_shadow("m_6")
        self.assertEqual(switched_shadow, [{"role": "model", "parts": [{"text": "Hello"}]}])
        self.assertNotIn("thoughtSignature", json.dumps(switched_shadow))

        switched_thread = sess_mgr.get_thread_history("sub_6")
        self.assertEqual(switched_thread, [{"role": "model", "parts": [{"text": "Draft"}]}])
        self.assertNotIn("thoughtSignature", json.dumps(switched_thread))

    def test_t7_run_migration_011_end_to_end_and_idempotent(self) -> None:
        """T7 : Migration 011 via run_pending_migrations (dry_run, apply, idempotence)."""
        uid = "u_t7"
        cid = "c_t7"
        id_path = self.users_root / uid / "identity.db"
        sess_path = self.users_root / uid / "chats" / cid / "session.db"
        _create_v3_identity_db(id_path)
        _create_v3_session_db(sess_path)

        with contextlib.closing(sqlite3.connect(str(id_path))) as conn:
            conn.execute(
                "INSERT INTO echo_settings (key, value, updated_at) VALUES ('last_model', 'MODEL_DISTILLATION', 100)"
            )
            conn.commit()
        with contextlib.closing(sqlite3.connect(str(sess_path))) as conn:
            conn.execute(
                "INSERT INTO message_shadows (message_id, parent_id, role, full_parts_json, model_id, updated_at) "
                "VALUES ('m_7', NULL, 'assistant', ?, 'MODEL_IMAGE_GEN', 100)",
                (json.dumps([{"role": "model", "parts": [{"text": "img"}]}]),),
            )
            conn.commit()

        user_settings = {
            "functions": {
                "valves": {
                    "echo_orchestrator": {
                        "API_PRIORITY": "flex",
                        "ENABLE_PAID_CREDITS": True,
                    }
                }
            }
        }
        with contextlib.closing(sqlite3.connect(str(self.webui_db))) as wconn:
            wconn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER)")
            wconn.execute("CREATE TABLE user (id TEXT PRIMARY KEY, settings TEXT)")
            wconn.execute(
                "INSERT INTO user (id, settings) VALUES (?, ?)",
                (uid, json.dumps(user_settings)),
            )
            wconn.commit()

        other_ids = [
            mid for mid, _ in echo_migrations.discover_migrations() if mid != _MIGRATION_011_ID
        ]

        # 1. Pré-vol dry_run_only=True
        rep_dry = echo_migrations.run_pending_migrations(applied_ids=other_ids, dry_run_only=True)
        self.assertIsNone(rep_dry["error"])
        self.assertEqual(rep_dry["newly_applied"], [])
        dry_res = rep_dry["results"][_MIGRATION_011_ID]["dry_run"]
        self.assertTrue(dry_res["admin_config_initialized"])
        self.assertEqual(dry_res["user_valves_migrated"], 1)
        self.assertGreaterEqual(dry_res["legacy_model_refs_renamed"], 2)

        with contextlib.closing(sqlite3.connect(str(self.webui_db))) as wconn:
            self.assertIsNone(
                wconn.execute("SELECT value FROM config WHERE key = 'echo.models_admin_config'").fetchone()
            )
        with contextlib.closing(sqlite3.connect(str(id_path))) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)

        # 2. Application réelle
        rep_apply = echo_migrations.run_pending_migrations(applied_ids=other_ids, dry_run_only=False)
        self.assertIsNone(rep_apply["error"])
        self.assertEqual(rep_apply["newly_applied"], [_MIGRATION_011_ID])

        with contextlib.closing(sqlite3.connect(str(self.webui_db))) as wconn:
            cfg_row = wconn.execute(
                "SELECT value FROM config WHERE key = 'echo.models_admin_config'"
            ).fetchone()
            self.assertIsNotNone(cfg_row)
            assert cfg_row is not None
            cfg = json.loads(cfg_row[0])
            self.assertIn("MODEL_DIONYSOS", cfg["bindings"])
            self.assertIn("MODEL_HEPHAESTUS", cfg["bindings"])
            self.assertEqual(cfg["bindings"]["MODEL_PEITHO"]["engine_id"], "microsoft-edgetts")

        with contextlib.closing(sqlite3.connect(str(id_path))) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                conn.execute("SELECT value FROM echo_settings WHERE key = 'last_model'").fetchone()[0],
                "MODEL_DIONYSOS",
            )
            b_row = conn.execute(
                "SELECT engine_id, options_json FROM user_model_bindings WHERE role_key = 'CHAT_ENGINE'"
            ).fetchone()
            self.assertIsNotNone(b_row)
            assert b_row is not None
            opts = json.loads(b_row[1])
            self.assertEqual(opts.get("service_tier"), "flex")
            self.assertIs(opts.get("enable_paid_credits"), True)

        eng_u_path = self.users_root / uid / "engine-gemini-codeassist.db"
        self.assertTrue(eng_u_path.is_file())
        with contextlib.closing(sqlite3.connect(str(eng_u_path))) as econn:
            kv = dict(econn.execute("SELECT key, value FROM engine_kv").fetchall())
        self.assertEqual(kv.get("enable_paid_credits"), "true")

        with contextlib.closing(sqlite3.connect(str(sess_path))) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                conn.execute("SELECT model_id FROM message_shadows WHERE message_id = 'm_7'").fetchone()[0],
                "MODEL_HEPHAESTUS",
            )

        # 3. Second passage (idempotence)
        rep_second = echo_migrations.run_pending_migrations(applied_ids=other_ids, dry_run_only=False)
        self.assertIsNone(rep_second["error"])
        sec_res = rep_second["results"][_MIGRATION_011_ID]["apply"]
        self.assertFalse(sec_res["admin_config_initialized"])
        self.assertEqual(sec_res["legacy_model_refs_renamed"], 0)
        self.assertEqual(sec_res["counts"]["migrated"], 0)

    def test_t8_clone_and_partial_fork_prune_engine_dbs(self) -> None:
        """T8 : Clonage complet et fork partiel répliquent et élaguent les engine-*.db."""
        uid = "u_t8"
        orig_cid = "c_t8_orig"
        full_cid = "c_t8_full"
        fork_cid = "c_t8_fork"

        mgr = EchoStateManager(user_id=uid, chat_id=orig_cid, db_root_dir=str(self.users_root))
        mgr.save_message_shadow(
            "m_1", orig_cid, "assistant",
            [{"role": "model", "parts": [{"functionCall": {"id": "c_1", "name": "t1", "args": {}}, "thoughtSignature": "sig_m1"}]}],
            updated_at=1000, model_id="MODEL_ZEPHYR",
        )
        mgr.save_tool_call("c_1", "t1", {}, message_id="m_1", continuity_state={"primary_sig": "sig_c1"})
        mgr.save_thread_step("sub_1", orig_cid, "MODEL_HEPHAESTUS", 0, "model", [{"text": "s0", "thoughtSignature": "sig_t0"}])
        # Forcer updated_at déterministes pour le fork partiel (cutoff=1000)
        with contextlib.closing(sqlite3.connect(mgr.db_path)) as conn:
            conn.execute("UPDATE tool_calls SET timestamp = 1000 WHERE call_id = 'c_1'")
            conn.execute("UPDATE cognitive_threads SET updated_at = 1000 WHERE sub_sid = 'sub_1' AND step_index = 0")
            conn.commit()

        mgr.save_message_shadow(
            "m_2", orig_cid, "assistant",
            [{"role": "model", "parts": [{"functionCall": {"id": "c_2", "name": "t2", "args": {}}, "thoughtSignature": "sig_m2"}]}],
            updated_at=2000, model_id="MODEL_APOLLO",
        )
        mgr.save_tool_call("c_2", "t2", {}, message_id="m_2", continuity_state={"primary_sig": "sig_c2"})
        mgr.save_thread_step("sub_2", orig_cid, "MODEL_HEPHAESTUS", 0, "model", [{"text": "s2", "thoughtSignature": "sig_t2"}])
        with contextlib.closing(sqlite3.connect(mgr.db_path)) as conn:
            conn.execute("UPDATE tool_calls SET timestamp = 2000 WHERE call_id = 'c_2'")
            conn.execute("UPDATE cognitive_threads SET updated_at = 2000 WHERE sub_sid = 'sub_2' AND step_index = 0")
            conn.commit()

        # Clonage complet
        echo_session_clone.sync_cloned_session(uid, orig_cid, full_cid)
        full_eng = self.users_root / uid / "chats" / full_cid / "engine-gemini-codeassist.db"
        self.assertTrue(full_eng.is_file())
        with contextlib.closing(sqlite3.connect(str(full_eng))) as econn:
            self.assertEqual(
                {r[0] for r in econn.execute("SELECT message_id FROM turn_continuity").fetchall()},
                {"m_1", "m_2"},
            )
            self.assertEqual(
                {r[0] for r in econn.execute("SELECT call_id FROM call_continuity").fetchall()},
                {"c_1", "c_2"},
            )
            self.assertEqual(
                {(r[0], r[1]) for r in econn.execute("SELECT sub_sid, step_index FROM thread_continuity").fetchall()},
                {("sub_1", 0), ("sub_2", 0)},
            )

        # Fork partiel au message m_1
        cutoff_ts, is_partial = echo_session_clone.sync_cloned_session(
            uid, orig_cid, fork_cid, forked_msg_id="m_1", live_msg_ids={"m_1"}
        )
        self.assertTrue(is_partial)
        self.assertEqual(cutoff_ts, 1000)

        fork_eng = self.users_root / uid / "chats" / fork_cid / "engine-gemini-codeassist.db"
        self.assertTrue(fork_eng.is_file())
        with contextlib.closing(sqlite3.connect(str(fork_eng))) as econn:
            self.assertEqual(
                {r[0] for r in econn.execute("SELECT message_id FROM turn_continuity").fetchall()},
                {"m_1"},
            )
            self.assertEqual(
                {r[0] for r in econn.execute("SELECT call_id FROM call_continuity").fetchall()},
                {"c_1"},
            )
            self.assertEqual(
                {(r[0], r[1]) for r in econn.execute("SELECT sub_sid, step_index FROM thread_continuity").fetchall()},
                {("sub_1", 0)},
            )

    def test_t9_resumed_session_purges_tool_calls_and_engine_dbs(self) -> None:
        """T9 : Reprise distillée purge tool_calls et ne laisse aucun engine-*.db dans la session cible."""
        uid = "u_t9"
        orig_cid = "c_t9_orig"
        new_cid = "c_t9_resumed"

        mgr = EchoStateManager(user_id=uid, chat_id=orig_cid, db_root_dir=str(self.users_root))
        mgr.save_message_shadow(
            "m_9", orig_cid, "assistant",
            [{"role": "model", "parts": [{"text": "ok", "thoughtSignature": "sig_9"}]}],
            updated_at=1000,
        )
        mgr.save_tool_call("c_9", "run_cmd", {"c": "ls"}, message_id="m_9", continuity_state={"primary_sig": "sig_c9"})
        orig_dir = self.users_root / uid / "chats" / orig_cid
        self.assertTrue(_list_engine_dbs(orig_dir))

        echo_session_clone.sync_resumed_session(uid, orig_cid, new_cid)

        new_dir = self.users_root / uid / "chats" / new_cid
        self.assertEqual(_list_engine_dbs(new_dir), [])
        new_sess = new_dir / "session.db"
        self.assertTrue(new_sess.is_file())
        with contextlib.closing(sqlite3.connect(str(new_sess))) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM message_shadows").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cognitive_threads").fetchone()[0], 0)

    def test_t10_gc_purges_dead_branch_across_session_and_engine_db(self) -> None:
        """T10 : gc_session_db purge les branches mortes dans session.db ET dans engine-*.db."""
        uid = "u_t10"
        cid = "c_t10"
        now_ts = int(time.time())
        old_ts = now_ts - 7200

        mgr = EchoStateManager(user_id=uid, chat_id=cid, db_root_dir=str(self.users_root))
        mgr.save_message_shadow(
            "m_live", cid, "assistant",
            [{"role": "model", "parts": [{"functionCall": {"id": "c_live", "name": "f_live", "args": {}}, "thoughtSignature": "sig_live"}]}],
            updated_at=old_ts,
        )
        mgr.save_tool_call("c_live", "f_live", {}, message_id="m_live", continuity_state={"primary_sig": "sig_c_live"})

        mgr.save_message_shadow(
            "m_dead", cid, "assistant",
            [{"role": "model", "parts": [{"functionCall": {"id": "c_dead", "name": "f_dead", "args": {}}, "thoughtSignature": "sig_dead"}]}],
            updated_at=old_ts,
        )
        mgr.save_tool_call("c_dead", "f_dead", {}, message_id="m_dead", continuity_state={"primary_sig": "sig_c_dead"})

        with contextlib.closing(sqlite3.connect(mgr.db_path)) as conn:
            conn.execute("UPDATE tool_calls SET timestamp = ?", (old_ts,))
            conn.executemany(
                "INSERT INTO rag_index_state (message_id, embedded_at) VALUES (?, ?)",
                [("m_live", old_ts), ("m_dead", old_ts)],
            )
            conn.commit()

        # webui.db minimale avec uniquement m_live dans la branche active
        with contextlib.closing(sqlite3.connect(str(self.webui_db))) as wconn:
            wconn.execute("CREATE TABLE chat (id TEXT PRIMARY KEY, chat TEXT)")
            wconn.execute(
                "INSERT INTO chat (id, chat) VALUES (?, ?)",
                (cid, json.dumps({"history": {"messages": {"m_live": {"id": "m_live", "role": "assistant"}}}})),
            )
            wconn.commit()

        with contextlib.closing(sqlite3.connect(str(self.webui_db))) as wconn:
            gc_res = echo_session_gc.gc_session_db(
                mgr.db_path, wconn, cid, grace_ts=float(now_ts - 60), dry_run=False
            )

        self.assertEqual(gc_res["status"], "purged")
        self.assertGreaterEqual(gc_res["counts"]["engine_continuity"], 2)

        with contextlib.closing(sqlite3.connect(mgr.db_path)) as conn:
            self.assertEqual(
                {r[0] for r in conn.execute("SELECT message_id FROM message_shadows").fetchall()},
                {"m_live"},
            )
            self.assertEqual(
                {r[0] for r in conn.execute("SELECT call_id FROM tool_calls").fetchall()},
                {"c_live"},
            )
            self.assertEqual(
                {r[0] for r in conn.execute("SELECT message_id FROM rag_index_state").fetchall()},
                {"m_live"},
            )

        eng_path = self.users_root / uid / "chats" / cid / "engine-gemini-codeassist.db"
        with contextlib.closing(sqlite3.connect(str(eng_path))) as econn:
            self.assertEqual(
                {r[0] for r in econn.execute("SELECT message_id FROM turn_continuity").fetchall()},
                {"m_live"},
            )
            self.assertEqual(
                {r[0] for r in econn.execute("SELECT call_id FROM call_continuity").fetchall()},
                {"c_live"},
            )

    def test_deleted_engine_id_degrades_gracefully_without_keyerror(self) -> None:
        """Phase 3 : un engine_id inconnu/supprimé ne provoque aucun KeyError dans EchoStateManager."""
        uid = "u_del_eng"
        cid = "c_del_eng"
        mgr = EchoStateManager(user_id=uid, chat_id=cid, db_root_dir=str(self.users_root))
        echo_db_schema.ensure_db(mgr.db_path, echo_db_schema.DB_KIND_SESSION)
        with contextlib.closing(sqlite3.connect(mgr.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO echo_settings (key, value, updated_at) VALUES ('engine_id', 'deleted-engine-x', 1000)"
            )
            conn.commit()

        # Réinitialise le cache mémoire pour forcer la lecture SQLite
        mgr._cached_session_engine_id = None
        self.assertEqual(mgr.get_session_engine_id(), "deleted-engine-x")

        parts = [{"role": "model", "parts": [{"text": "preserved text"}]}]
        mgr.save_message_shadow("m_del_1", cid, "assistant", parts, updated_at=1001, model_id="MODEL_ZEPHYR")
        self.assertEqual(mgr.get_message_shadow("m_del_1"), parts)

        lineage = mgr.get_shadow_branch_lineage("m_del_1", hydrate_continuity=True)
        self.assertEqual(len(lineage), 1)
        self.assertEqual(lineage[0]["parts"], parts)

        active = mgr.get_active_branch_shadows(["m_del_1"], hydrate_continuity=True)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["parts"], parts)

        # identity.db avec engine_id obsolète ignoré au profit du default
        mgr_id = EchoStateManager(user_id="u_del_id", db_root_dir=str(self.users_root))
        echo_db_schema.ensure_db(mgr_id.identity_db_path, echo_db_schema.DB_KIND_IDENTITY)
        with contextlib.closing(sqlite3.connect(mgr_id.identity_db_path)) as iconn:
            iconn.execute(
                "INSERT INTO user_model_bindings (role_key, engine_id, tech_model_id, options_json, updated_at) "
                "VALUES ('CHAT_ENGINE', 'deleted-engine-x', '', '{}', 1000)"
            )
            iconn.execute(
                "INSERT INTO engine_credentials (engine_id, auth_mode, credentials_enc, enabled, updated_at) "
                "VALUES ('deleted-engine-y', 'api_key', '', 1, 1000)"
            )
            iconn.commit()
        self.assertEqual(mgr_id.get_session_engine_id(default="gemini-codeassist"), "gemini-codeassist")


if __name__ == "__main__":
    unittest.main()
