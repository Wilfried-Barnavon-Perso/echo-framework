# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires pour le moteur déclaratif de migrations ECHO (14-owui-libs/echo_migrations.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
MIGRATION_NAME_RE = re.compile(r"^[0-9]{3}_[a-zA-Z0-9_]+$")

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


_ORIG_SYS_PATH = list(sys.path)
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))
try:
    import echo_migrations
finally:
    sys.path[:] = _ORIG_SYS_PATH


class _TempDataDir:
    """Contexte isolant ECHO_DATA_DIR / DATA_DIR sur un répertoire temporaire."""

    def __init__(self) -> None:
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self._old_echo_data_dir: str | None = None
        self._old_data_dir: str | None = None
        self.path: Path = Path()

    def __enter__(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name)
        self._old_echo_data_dir = os.environ.get("ECHO_DATA_DIR")
        self._old_data_dir = os.environ.get("DATA_DIR")
        os.environ["ECHO_DATA_DIR"] = str(self.path)
        os.environ["DATA_DIR"] = str(self.path)
        return self.path

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._old_echo_data_dir is None:
            os.environ.pop("ECHO_DATA_DIR", None)
        else:
            os.environ["ECHO_DATA_DIR"] = self._old_echo_data_dir
        if self._old_data_dir is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self._old_data_dir
        if self._tmp is not None:
            self._tmp.cleanup()


def _create_webui_db(
    db_path: Path,
    rows: list[tuple[str, str, dict[str, Any], int]] | None = None,
    with_chat_view_table: bool = True,
) -> None:
    """Initialise une base webui.db minimale de test."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
        if with_chat_view_table:
            conn.execute(
                "CREATE TABLE chat_view_state ("
                "user_id TEXT NOT NULL, "
                "chat_id TEXT NOT NULL, "
                "state TEXT NOT NULL, "
                "updated_at INTEGER NOT NULL, "
                "PRIMARY KEY (user_id, chat_id))"
            )
            for user_id, chat_id, state_dict, updated_at in rows or []:
                conn.execute(
                    "INSERT INTO chat_view_state (user_id, chat_id, state, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, chat_id, json.dumps(state_dict), updated_at),
                )
        conn.commit()
    finally:
        conn.close()


class TestEchoMigrations(unittest.TestCase):
    """Couvre discover_migrations et run_pending_migrations sur echo_migrations.py."""

    def setUp(self) -> None:
        self._saved_sys_path = list(sys.path)
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))

    def tearDown(self) -> None:
        sys.path[:] = self._saved_sys_path

    def test_discover_migrations_returns_sorted_valid_scripts(self) -> None:
        """Vérifie que discover_migrations() retourne des couples (name, path) triés et valides."""
        discovered = echo_migrations.discover_migrations()
        self.assertIsInstance(discovered, list)

        names: list[str] = []
        for item in discovered:
            self.assertIsInstance(item, tuple)
            self.assertEqual(len(item), 2)
            name, mig_path = item
            self.assertIsInstance(name, str)
            self.assertRegex(name, MIGRATION_NAME_RE)
            resolved = Path(mig_path)
            self.assertTrue(resolved.is_file(), f"Script manquant: {resolved}")
            names.append(name)

        self.assertEqual(names, sorted(names))

    def test_run_pending_migrations_dry_run_is_idempotent(self) -> None:
        """Vérifie que run_pending_migrations(dry_run_only=True) est sans erreur et idempotent."""
        discovered_names = [name for name, _ in echo_migrations.discover_migrations()]
        with _TempDataDir() as tmpdir:
            _create_webui_db(tmpdir / "webui.db")

            report_1 = echo_migrations.run_pending_migrations(dry_run_only=True)
            report_2 = echo_migrations.run_pending_migrations(dry_run_only=True)

        for report in (report_1, report_2):
            self.assertIsNone(report["error"])
            self.assertEqual(report["newly_applied"], [])
            self.assertEqual(report["discovered"], discovered_names)
            for mig_id in discovered_names:
                self.assertIn(mig_id, report["results"])
                self.assertIn("dry_run", report["results"][mig_id])
                self.assertNotIn("apply", report["results"][mig_id])

    def test_run_pending_migrations_applies_synthetic_migration_once(self) -> None:
        """Vérifie l'application unique d'une migration synthétique et le no-op ultérieur."""
        with _TempDataDir() as tmpdir:
            db_path = tmpdir / "webui.db"
            _create_webui_db(db_path)

            synth_dir = tmpdir / "synthetic_migrations"
            synth_dir.mkdir(parents=True, exist_ok=True)
            (synth_dir / "001_test_migration.py").write_text(
                "import os\n"
                "import sqlite3\n"
                "from pathlib import Path\n\n"
                "def run(dry_run: bool = True) -> dict:\n"
                "    if dry_run:\n"
                "        return {'dry_run': True, 'inserted': 0}\n"
                "    db = Path(os.environ['ECHO_DATA_DIR']) / 'webui.db'\n"
                "    conn = sqlite3.connect(str(db))\n"
                "    try:\n"
                "        conn.execute('CREATE TABLE IF NOT EXISTS synth_marker (id INTEGER PRIMARY KEY, tag TEXT)')\n"
                "        conn.execute(\"INSERT INTO synth_marker (tag) VALUES ('ok')\")\n"
                "        conn.commit()\n"
                "    finally:\n"
                "        conn.close()\n"
                "    return {'dry_run': False, 'inserted': 1}\n",
                encoding="utf-8",
            )

            try:
                with mock.patch.object(echo_migrations, "MIGRATIONS_DIR", str(synth_dir)):
                    first_report = echo_migrations.run_pending_migrations(migrations_dir=str(synth_dir))
                    self.assertIsNone(first_report["error"])
                    self.assertEqual(first_report["newly_applied"], ["001_test_migration"])
                    self.assertEqual(first_report["results"]["001_test_migration"]["dry_run"], {"dry_run": True, "inserted": 0})
                    self.assertEqual(first_report["results"]["001_test_migration"]["apply"], {"dry_run": False, "inserted": 1})

                    second_report = echo_migrations.run_pending_migrations(
                        applied_ids=first_report["newly_applied"],
                        migrations_dir=str(synth_dir),
                    )
                    self.assertIsNone(second_report["error"])
                    self.assertEqual(second_report["newly_applied"], [])
                    self.assertEqual(second_report["skipped"], ["001_test_migration"])

                conn = sqlite3.connect(str(db_path))
                try:
                    rows = conn.execute("SELECT tag FROM synth_marker").fetchall()
                finally:
                    conn.close()
                self.assertEqual(rows, [("ok",)])
            finally:
                sys.modules.pop("echo_migration_001_test_migration", None)


class TestMigration008RekeyMetaArtifactPointIds(unittest.TestCase):
    """Couvre 008_rekey_meta_artifact_point_ids.py (dry-run, rekeying, collisions, idempotence)."""

    @staticmethod
    def _load_mig008():
        mig_path = LIBS_DIR / "migrations" / "008_rekey_meta_artifact_point_ids.py"
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))
        spec = importlib.util.spec_from_file_location("echo_migration_008_test", str(mig_path))
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _build_fake_qdrant(store: dict[str, dict[str, Any]], call_log: list[tuple[str, str, Any]]):
        def fake_request(url: str, method: str = "GET", payload: dict[str, Any] | None = None):
            call_log.append((method, url, payload))
            if method == "GET" and url.endswith("/collections/echo_meta_artifacts"):
                return 200, {"status": "ok"}
            if method == "POST" and url.endswith("/points/scroll"):
                pts = [dict(v) for v in store.values()]
                return 200, {"result": {"points": pts, "next_page_offset": None}}
            if method == "PUT" and "/points" in url:
                for pt in (payload or {}).get("points", []):
                    store[str(pt["id"])] = {
                        "id": str(pt["id"]),
                        "vector": list(pt["vector"]),
                        "payload": dict(pt["payload"]),
                    }
                return 200, {"status": "ok"}
            if method == "POST" and "/points/delete" in url:
                for pid in (payload or {}).get("points", []):
                    store.pop(str(pid), None)
                return 200, {"status": "ok"}
            raise AssertionError(f"Requête Qdrant inattendue: {method} {url}")

        return fake_request

    def test_dry_run_handles_unreachable_and_missing_collection(self) -> None:
        mig = self._load_mig008()

        with mock.patch.object(mig, "_qdrant_request", side_effect=mig._QdrantNetworkError("down")):
            rep_unreach = mig.run(dry_run=True)
            self.assertTrue(rep_unreach["skipped"])
            self.assertEqual(rep_unreach["reason"], "qdrant_unreachable")
            with self.assertRaises(mig._QdrantNetworkError):
                mig.run(dry_run=False)

        with mock.patch.object(mig, "_qdrant_request", return_value=(404, {})):
            rep_missing = mig.run(dry_run=True)
            self.assertTrue(rep_missing["skipped"])
            self.assertEqual(rep_missing["reason"], "collection_not_found")

    def test_dry_run_detects_mismatches_without_mutation(self) -> None:
        mig = self._load_mig008()
        uid = "992c21d5-289c-43ae-a945-b10c1684ad8b"
        old_uid = "dedb3d7a-5a5b-4301-b3e2-b46f3844a2e1"
        mid = "regle_gestion_codex_publication"
        wrong_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{old_uid}_{mid}"))

        store = {
            wrong_id: {
                "id": wrong_id,
                "vector": [0.1, 0.2, 0.3],
                "payload": {"user_id": uid, "memory_id": mid, "timestamp": 1794303804},
            },
            "invalid-pt": {
                "id": "invalid-pt",
                "vector": [0.4],
                "payload": {"user_id": "", "memory_id": "x"},
            },
        }
        calls: list[tuple[str, str, Any]] = []
        with mock.patch.object(mig, "_qdrant_request", side_effect=self._build_fake_qdrant(store, calls)):
            rep = mig.run(dry_run=True)

        self.assertTrue(rep["dry_run"])
        self.assertFalse(rep["skipped"])
        self.assertEqual(rep["points_scanned"], 2)
        self.assertEqual(rep["points_mismatched"], 1)
        self.assertEqual(rep["points_rekeyed"], 0)
        self.assertEqual(rep["points_deleted"], 0)
        self.assertEqual(rep["points_skipped_invalid"], 1)
        self.assertIn(wrong_id, store)
        self.assertFalse(any(m == "PUT" or "/points/delete" in u for m, u, _ in calls))

    def test_apply_rekeys_upsert_before_delete_and_is_idempotent(self) -> None:
        mig = self._load_mig008()
        uid = "992c21d5-289c-43ae-a945-b10c1684ad8b"
        old_uid = "dedb3d7a-5a5b-4301-b3e2-b46f3844a2e1"
        mid = "orchestrator_interaction_protocol_v1"
        wrong_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{old_uid}_{mid}"))
        expected_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_{mid}"))
        vec = [0.25, 0.75, -0.5]
        payload = {
            "user_id": uid,
            "memory_id": mid,
            "artifact_name": "alignment_profile",
            "summary": "Protocole",
            "timestamp": 1791133920,
        }

        store = {
            wrong_id: {"id": wrong_id, "vector": list(vec), "payload": dict(payload)},
        }
        calls: list[tuple[str, str, Any]] = []
        with mock.patch.object(mig, "_qdrant_request", side_effect=self._build_fake_qdrant(store, calls)):
            rep1 = mig.run(dry_run=False)
            rep2 = mig.run(dry_run=False)

        self.assertEqual(rep1["points_mismatched"], 1)
        self.assertEqual(rep1["points_rekeyed"], 1)
        self.assertEqual(rep1["points_deleted"], 1)
        self.assertEqual(rep1["collisions_deduped"], 0)
        self.assertNotIn(wrong_id, store)
        self.assertIn(expected_id, store)
        self.assertEqual(store[expected_id]["vector"], vec)
        self.assertEqual(store[expected_id]["payload"], payload)

        # Vérifie l'ordre strict : PUT /points avant POST /points/delete
        put_idx = next(i for i, (m, u, _) in enumerate(calls) if m == "PUT" and "/points" in u)
        del_idx = next(i for i, (m, u, _) in enumerate(calls) if m == "POST" and "/points/delete" in u)
        self.assertLess(put_idx, del_idx)

        # Idempotence sur la 2ème passe
        self.assertEqual(rep2["points_mismatched"], 0)
        self.assertEqual(rep2["points_rekeyed"], 0)
        self.assertEqual(rep2["points_deleted"], 0)

    def test_collision_keeps_newest_and_dedupes_duplicates(self) -> None:
        mig = self._load_mig008()
        uid = "user-a"

        # Cas 1 : point canonique déjà présent et plus récent -> conservé, ancien supprimé sans upsert
        mid1 = "mem_keep_canonical"
        exp1 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_{mid1}"))
        old1 = "11111111-1111-5111-8111-111111111111"

        # Cas 2 : point désynchronisé plus récent que le canonique -> écrase le canonique, ancien supprimé
        mid2 = "mem_override_canonical"
        exp2 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_{mid2}"))
        old2 = "22222222-2222-5222-8222-222222222222"

        # Cas 3 : deux anciens points convergent vers le même exp3 -> garde le plus récent, purge les 2
        mid3 = "mem_two_legacy"
        exp3 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_{mid3}"))
        old3a = "33333333-3333-5333-8333-33333333333a"
        old3b = "33333333-3333-5333-8333-33333333333b"

        store = {
            exp1: {
                "id": exp1,
                "vector": [1.0],
                "payload": {"user_id": uid, "memory_id": mid1, "timestamp": 200, "v": "new"},
            },
            old1: {
                "id": old1,
                "vector": [0.0],
                "payload": {"user_id": uid, "memory_id": mid1, "timestamp": 100, "v": "old"},
            },
            exp2: {
                "id": exp2,
                "vector": [0.1],
                "payload": {"user_id": uid, "memory_id": mid2, "timestamp": 100, "v": "stale"},
            },
            old2: {
                "id": old2,
                "vector": [0.9],
                "payload": {"user_id": uid, "memory_id": mid2, "timestamp": 300, "v": "fresh"},
            },
            old3a: {
                "id": old3a,
                "vector": [0.3],
                "payload": {"user_id": uid, "memory_id": mid3, "timestamp": 150, "v": "a"},
            },
            old3b: {
                "id": old3b,
                "vector": [0.4],
                "payload": {"user_id": uid, "memory_id": mid3, "timestamp": 250, "v": "b"},
            },
        }
        calls: list[tuple[str, str, Any]] = []
        with mock.patch.object(mig, "_qdrant_request", side_effect=self._build_fake_qdrant(store, calls)):
            rep = mig.run(dry_run=False)

        self.assertEqual(rep["points_mismatched"], 4)
        self.assertEqual(rep["points_rekeyed"], 2)  # exp2 + exp3 uniquement
        self.assertEqual(rep["collisions_deduped"], 3)  # old1 + old2 + (old3a/old3b - 1)
        self.assertEqual(rep["points_deleted"], 4)
        self.assertEqual(set(store.keys()), {exp1, exp2, exp3})
        self.assertEqual(store[exp1]["payload"]["v"], "new")
        self.assertEqual(store[exp2]["payload"]["v"], "fresh")
        self.assertEqual(store[exp2]["vector"], [0.9])
        self.assertEqual(store[exp3]["payload"]["v"], "b")
        self.assertEqual(store[exp3]["vector"], [0.4])


class TestMigration009PrefixMetaArtifactMemoryIds(unittest.TestCase):
    """Couvre 009_prefix_meta_artifact_memory_ids.py (dry-run, préfixage, collisions, idempotence)."""

    @staticmethod
    def _load_mig009():
        mig_path = LIBS_DIR / "migrations" / "009_prefix_meta_artifact_memory_ids.py"
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))
        spec = importlib.util.spec_from_file_location("echo_migration_009_test", str(mig_path))
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _build_fake_qdrant(store: dict[str, dict[str, Any]], call_log: list[tuple[str, str, Any]]):
        def fake_request(url: str, method: str = "GET", payload: dict[str, Any] | None = None):
            call_log.append((method, url, payload))
            if method == "GET" and url.endswith("/collections/echo_meta_artifacts"):
                return 200, {"status": "ok"}
            if method == "POST" and url.endswith("/points/scroll"):
                pts = [dict(v) for v in store.values()]
                return 200, {"result": {"points": pts, "next_page_offset": None}}
            if method == "PUT" and "/points" in url:
                for pt in (payload or {}).get("points", []):
                    store[str(pt["id"])] = {
                        "id": str(pt["id"]),
                        "vector": list(pt["vector"]),
                        "payload": dict(pt["payload"]),
                    }
                return 200, {"status": "ok"}
            if method == "POST" and "/points/delete" in url:
                for pid in (payload or {}).get("points", []):
                    store.pop(str(pid), None)
                return 200, {"status": "ok"}
            raise AssertionError(f"Requête Qdrant inattendue: {method} {url}")

        return fake_request

    def test_dry_run_handles_unreachable_and_missing_collection(self) -> None:
        mig = self._load_mig009()

        with mock.patch.object(mig, "_qdrant_request", side_effect=mig._QdrantNetworkError("down")):
            rep_unreach = mig.run(dry_run=True)
            self.assertTrue(rep_unreach["skipped"])
            self.assertEqual(rep_unreach["reason"], "qdrant_unreachable")
            with self.assertRaises(mig._QdrantNetworkError):
                mig.run(dry_run=False)

        with mock.patch.object(mig, "_qdrant_request", return_value=(404, {})):
            rep_missing = mig.run(dry_run=True)
            self.assertTrue(rep_missing["skipped"])
            self.assertEqual(rep_missing["reason"], "collection_not_found")

    def test_dry_run_detects_unprefixed_and_wrong_prefix_without_mutation(self) -> None:
        mig = self._load_mig009()
        uid = "user-009"
        old1 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_mem_redis"))
        old2 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_learn_x"))

        store = {
            old1: {
                "id": old1,
                "vector": [0.1, 0.2],
                "payload": {
                    "user_id": uid,
                    "memory_id": "mem_redis",
                    "artifact_name": "Profil d'Alignement",
                    "memory_importance": 3,
                    "timestamp": 100,
                },
            },
            old2: {
                "id": old2,
                "vector": [0.3, 0.4],
                "payload": {
                    "user_id": uid,
                    "memory_id": "learn_x",
                    "artifact_name": "alignment_profile",
                    "memory_importance": 2,
                    "timestamp": 120,
                },
            },
        }
        calls: list[tuple[str, str, Any]] = []
        with mock.patch.object(mig, "_qdrant_request", side_effect=self._build_fake_qdrant(store, calls)):
            rep = mig.run(dry_run=True)

        self.assertTrue(rep["dry_run"])
        self.assertFalse(rep["skipped"])
        self.assertEqual(rep["points_scanned"], 2)
        self.assertGreater(rep["points_migrated"], 0)
        self.assertEqual(rep["points_migrated"], 2)
        self.assertEqual(rep["points_rekeyed"], 2)
        self.assertEqual(rep["points_deleted"], 0)
        self.assertIn(old1, store)
        self.assertIn(old2, store)
        self.assertEqual(store[old1]["payload"]["memory_id"], "mem_redis")
        self.assertFalse(any(m == "PUT" or "/points/delete" in u for m, u, _ in calls))

    def test_apply_prefixes_and_rekeys_upsert_before_delete_and_is_idempotent(self) -> None:
        mig = self._load_mig009()
        uid = "user-009"
        old1 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_mem_redis"))
        old2 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_learn_x"))
        exp1 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_pref_mem_redis"))
        exp2 = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_pref_x"))

        store = {
            old1: {
                "id": old1,
                "vector": [0.1, 0.2],
                "payload": {
                    "user_id": uid,
                    "memory_id": "mem_redis",
                    "artifact_name": "Profil d'Alignement",
                    "memory_importance": 3,
                    "timestamp": 100,
                },
            },
            old2: {
                "id": old2,
                "vector": [0.3, 0.4],
                "payload": {
                    "user_id": uid,
                    "memory_id": "learn_x",
                    "artifact_name": "alignment_profile",
                    "memory_importance": 2,
                    "timestamp": 120,
                },
            },
        }
        calls: list[tuple[str, str, Any]] = []
        with mock.patch.object(mig, "_qdrant_request", side_effect=self._build_fake_qdrant(store, calls)):
            rep1 = mig.run(dry_run=False)
            rep2_dry = mig.run(dry_run=True)
            rep2_apply = mig.run(dry_run=False)

        self.assertEqual(rep1["points_migrated"], 2)
        self.assertEqual(rep1["points_rekeyed"], 2)
        self.assertEqual(rep1["points_deleted"], 2)
        self.assertNotIn(old1, store)
        self.assertNotIn(old2, store)
        self.assertEqual(store[exp1]["payload"]["memory_id"], "pref_mem_redis")
        self.assertEqual(store[exp1]["payload"]["artifact_name"], "alignment_profile")
        self.assertEqual(store[exp2]["payload"]["memory_id"], "pref_x")

        put_idx = next(i for i, (m, u, _) in enumerate(calls) if m == "PUT" and "/points" in u)
        del_idx = next(i for i, (m, u, _) in enumerate(calls) if m == "POST" and "/points/delete" in u)
        self.assertLess(put_idx, del_idx)

        self.assertEqual(rep2_dry["points_migrated"], 0)
        self.assertEqual(rep2_apply["points_migrated"], 0)
        self.assertEqual(rep2_apply["points_rekeyed"], 0)
        self.assertEqual(rep2_apply["points_deleted"], 0)

    def test_collision_keeps_newest_content_and_max_importance(self) -> None:
        mig = self._load_mig009()
        uid = "user-col"
        exp_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_pref_tone"))
        old_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{uid}_tone"))

        store = {
            exp_id: {
                "id": exp_id,
                "vector": [0.1],
                "payload": {
                    "user_id": uid,
                    "memory_id": "pref_tone",
                    "artifact_name": "alignment_profile",
                    "summary": "Ancien contenu",
                    "memory_importance": 4,
                    "timestamp": 100,
                },
            },
            old_id: {
                "id": old_id,
                "vector": [0.9],
                "payload": {
                    "user_id": uid,
                    "memory_id": "tone",
                    "artifact_name": "alignment_profile",
                    "summary": "Contenu le plus récent",
                    "memory_importance": 2,
                    "timestamp": 250,
                },
            },
        }
        calls: list[tuple[str, str, Any]] = []
        with mock.patch.object(mig, "_qdrant_request", side_effect=self._build_fake_qdrant(store, calls)):
            rep = mig.run(dry_run=False)

        self.assertEqual(rep["points_migrated"], 1)
        self.assertEqual(rep["points_deleted"], 1)
        self.assertEqual(rep["collisions_deduped"], 1)
        self.assertEqual(set(store.keys()), {exp_id})
        self.assertEqual(store[exp_id]["vector"], [0.9])
        self.assertEqual(store[exp_id]["payload"]["summary"], "Contenu le plus récent")
        self.assertEqual(store[exp_id]["payload"]["memory_importance"], 4)
        self.assertEqual(store[exp_id]["payload"]["memory_id"], "pref_tone")


if __name__ == "__main__":
    unittest.main()
