# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires pour la migration 004 (captures/clips browserviews legacy)."""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
MIGRATION_004_PATH = REPO_ROOT / "14-owui-libs" / "migrations" / "004_migrate_legacy_browserviews.py"
MIGRATION_005_PATH = REPO_ROOT / "14-owui-libs" / "migrations" / "005_migrate_legacy_browserviews_png.py"


def _load_migration_module(mod_name: str, mig_path: Path) -> Any:
    """Charge dynamiquement un script de migration SQLite."""
    spec = importlib.util.spec_from_file_location(mod_name, mig_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Impossible de charger le module: {mig_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration_004 = _load_migration_module("migration_004_browserviews", MIGRATION_004_PATH)
migration_005 = _load_migration_module("migration_005_browserviews_png", MIGRATION_005_PATH)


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


def _create_echo_resources_db(
    db_path: Path,
    rows: list[dict[str, Any]] | None = None,
) -> None:
    """Crée une base SQLite contenant la table echo_resources conforme au schéma."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE echo_resources ("
            "id TEXT PRIMARY KEY, "
            "name TEXT, "
            "resource_type TEXT, "
            "item_type TEXT, "
            "status TEXT, "
            "mime TEXT, "
            "summary TEXT, "
            "content TEXT, "
            "metadata TEXT, "
            "storage_path TEXT, "
            "git_tracked INTEGER DEFAULT 0, "
            "message_id TEXT, "
            "plan_goal TEXT, "
            "author_model TEXT, "
            "language TEXT, "
            "lines INTEGER, "
            "last_commit TEXT, "
            "commit_msg TEXT, "
            "created_at INTEGER, "
            "updated_at INTEGER"
            ")"
        )
        for row in rows or []:
            conn.execute(
                "INSERT INTO echo_resources ("
                "id, name, resource_type, item_type, status, mime, summary, content, "
                "metadata, storage_path, git_tracked, message_id, plan_goal, author_model, "
                "language, lines, last_commit, commit_msg, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["id"],
                    row.get("name"),
                    row.get("resource_type"),
                    row.get("item_type"),
                    row.get("status"),
                    row.get("mime"),
                    row.get("summary"),
                    row.get("content"),
                    row.get("metadata"),
                    row.get("storage_path"),
                    row.get("git_tracked", 0),
                    row.get("message_id"),
                    row.get("plan_goal"),
                    row.get("author_model"),
                    row.get("language"),
                    row.get("lines"),
                    row.get("last_commit"),
                    row.get("commit_msg"),
                    row.get("created_at", 1700000000),
                    row.get("updated_at", 1700000000),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _create_webui_file_db(
    db_path: Path,
    rows: list[tuple[str, str, str, str]] | None = None,
) -> None:
    """Crée une base webui.db minimale avec la table file."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE file ("
            "id TEXT PRIMARY KEY, "
            "user_id TEXT, "
            "filename TEXT, "
            "path TEXT"
            ")"
        )
        for row in rows or []:
            conn.execute(
                "INSERT INTO file (id, user_id, filename, path) VALUES (?, ?, ?, ?)",
                row,
            )
        conn.commit()
    finally:
        conn.close()


def _fetch_echo_resources(db_path: Path) -> dict[str, dict[str, Any]]:
    """Lit toutes les lignes de echo_resources indexées par id."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM echo_resources").fetchall()
        return {row["id"]: dict(row) for row in rows}
    finally:
        conn.close()


def _fetch_webui_files(db_path: Path) -> list[tuple[str, str, str, str]]:
    """Lit toutes les lignes de la table webui.db::file."""
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT id, user_id, filename, path FROM file ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


class TestMigration004Browserviews(unittest.TestCase):
    """Couvre les 3 passes de la migration 004 et son idempotence."""

    def test_empty_data_dir_returns_zero_stats(self) -> None:
        """DATA_DIR vide (sans users/ ni webui.db) retourne des compteurs à 0."""
        with _TempDataDir():
            stats = migration_004.run(dry_run=False)
            self.assertEqual(
                stats,
                {
                    "dry_run": False,
                    "chats_scanned": 0,
                    "files_moved": 0,
                    "symlinks_resolved": 0,
                    "dead_symlinks_removed": 0,
                    "user_files_cleaned": 0,
                    "session_rows_updated": 0,
                    "identity_rows_cleaned": 0,
                    "webui_rows_cleaned": 0,
                },
            )

    def test_dry_run_makes_no_mutations(self) -> None:
        """dry_run=True rapporte les compteurs attendus sans aucune mutation disque/SQLite."""
        with _TempDataDir() as root:
            chat_files = root / "users" / "u1" / "chats" / "c1" / "files"
            chat_files.mkdir(parents=True)
            frame_file = chat_files / "U_u1_C_c1_T_1_aaa_frame.jpg"
            clip_file = chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4"
            frame_file.write_bytes(b"jpg-data")
            clip_file.write_bytes(b"mp4-data")

            session_db = root / "users" / "u1" / "chats" / "c1" / "session.db"
            _create_echo_resources_db(
                session_db,
                [
                    {
                        "id": "res-1",
                        "name": "U_u1_C_c1_T_1_aaa_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://example.com"}),
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.jpg",
                    }
                ],
            )
            identity_db = root / "users" / "u1" / "identity.db"
            _create_echo_resources_db(
                identity_db,
                [
                    {
                        "id": "id-1",
                        "name": "U_u1_C_c1_T_1_aaa_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.jpg",
                    }
                ],
            )
            webui_db = root / "webui.db"
            _create_webui_file_db(
                webui_db,
                [
                    ("f-1", "u1", "U_u1_C_c1_T_1_aaa_frame.jpg", "/data/U_u1_C_c1_T_1_aaa_frame.jpg"),
                ],
            )

            stats = migration_004.run(dry_run=True)
            self.assertTrue(stats["dry_run"])
            self.assertEqual(stats["chats_scanned"], 1)
            self.assertEqual(stats["files_moved"], 2)
            self.assertEqual(stats["session_rows_updated"], 1)
            self.assertEqual(stats["identity_rows_cleaned"], 1)
            self.assertEqual(stats["webui_rows_cleaned"], 1)

            self.assertTrue(frame_file.is_file())
            self.assertTrue(clip_file.is_file())
            self.assertFalse((root / "users" / "u1" / "chats" / "c1" / "browserviews").exists())

            session_rows = _fetch_echo_resources(session_db)
            self.assertEqual(session_rows["res-1"]["resource_type"], "media")
            self.assertEqual(session_rows["res-1"]["status"], "ready")
            self.assertEqual(len(_fetch_echo_resources(identity_db)), 1)
            self.assertEqual(len(_fetch_webui_files(webui_db)), 1)

    def test_migrates_regular_files_and_normalizes_session_db_transient_vs_retained(self) -> None:
        """Déplace les captures/clips vers browserviews/ et normalise session.db."""
        with _TempDataDir() as root:
            chat_dir = root / "users" / "u1" / "chats" / "c1"
            chat_files = chat_dir / "files"
            chat_files.mkdir(parents=True)

            (chat_files / "U_u1_C_c1_T_1_aaa_frame.jpg").write_bytes(b"frame-1")
            (chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4").write_bytes(b"clip-1")
            (chat_files / "U_u1_C_c1_T_2_bbb_frame.jpg").write_bytes(b"orphan-frame")
            (chat_files / "notes.txt").write_text("keep-me", encoding="utf-8")

            session_db = chat_dir / "session.db"
            _create_echo_resources_db(
                session_db,
                [
                    {
                        "id": "res-legacy",
                        "name": "U_u1_C_c1_T_1_aaa_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://example.com", "action": "goto"}),
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.jpg",
                    },
                    {
                        "id": "res-retained-status",
                        "name": "U_u1_C_c1_T_3_ccc_frame.jpg",
                        "resource_type": "media",
                        "status": "retained",
                        "mime": "image/jpeg",
                        "metadata": json.dumps({"url": "https://retained.example"}),
                        "storage_path": "files/U_u1_C_c1_T_3_ccc_frame.jpg",
                    },
                    {
                        "id": "res-retained-meta",
                        "name": "U_u1_C_c1_T_4_ddd_frame.jpg",
                        "resource_type": "browserview",
                        "status": "ready",
                        "mime": "image/jpeg",
                        "metadata": json.dumps({"retained": True}),
                        "storage_path": "files/U_u1_C_c1_T_4_ddd_frame.jpg",
                    },
                ],
            )

            stats = migration_004.run(dry_run=False)
            self.assertEqual(stats["files_moved"], 3)
            self.assertEqual(stats["session_rows_updated"], 3)

            bv_dir = chat_dir / "browserviews"
            self.assertTrue((bv_dir / "U_u1_C_c1_T_1_aaa_frame.jpg").is_file())
            self.assertTrue((bv_dir / "U_u1_C_c1_T_1_aaa_clip.mp4").is_file())
            self.assertTrue((bv_dir / "U_u1_C_c1_T_2_bbb_frame.jpg").is_file())
            self.assertFalse((chat_files / "U_u1_C_c1_T_1_aaa_frame.jpg").exists())
            self.assertFalse((chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4").exists())
            self.assertFalse((chat_files / "U_u1_C_c1_T_2_bbb_frame.jpg").exists())

            self.assertTrue((chat_files / "notes.txt").is_file())
            self.assertFalse((bv_dir / "notes.txt").exists())

            rows = _fetch_echo_resources(session_db)
            self.assertEqual(len(rows), 3)

            legacy = rows["res-legacy"]
            self.assertEqual(legacy["resource_type"], "browserview")
            self.assertEqual(legacy["status"], "transient")
            self.assertEqual(legacy["storage_path"], "browserviews/U_u1_C_c1_T_1_aaa_frame.jpg")
            self.assertEqual(legacy["mime"], "image/jpeg")
            legacy_meta = json.loads(legacy["metadata"])
            self.assertIs(legacy_meta["retained"], False)
            self.assertEqual(legacy_meta["kind"], "browser_frame")
            self.assertEqual(legacy_meta["url"], "https://example.com")
            self.assertEqual(legacy_meta["action"], "goto")

            ret_status = rows["res-retained-status"]
            self.assertEqual(ret_status["resource_type"], "browserview")
            self.assertEqual(ret_status["status"], "retained")
            self.assertEqual(ret_status["storage_path"], "browserviews/U_u1_C_c1_T_3_ccc_frame.jpg")
            self.assertIs(json.loads(ret_status["metadata"])["retained"], True)

            ret_meta = rows["res-retained-meta"]
            self.assertEqual(ret_meta["resource_type"], "browserview")
            self.assertEqual(ret_meta["status"], "retained")
            self.assertEqual(ret_meta["storage_path"], "browserviews/U_u1_C_c1_T_4_ddd_frame.jpg")
            self.assertIs(json.loads(ret_meta["metadata"])["retained"], True)

    def test_resolves_migration_001_symlinks_and_cleans_user_files(self) -> None:
        """Résout les symlinks 001 multi-chats, supprime les liens morts et nettoie users/<uid>/files/."""
        with _TempDataDir() as root:
            user_files = root / "users" / "u1" / "files"
            user_files.mkdir(parents=True)
            shared_target = user_files / "shared_frame.jpg"
            single_target = user_files / "single_frame.jpg"
            shared_target.write_bytes(b"shared-jpg")
            single_target.write_bytes(b"single-jpg")

            c1_files = root / "users" / "u1" / "chats" / "c1" / "files"
            c2_files = root / "users" / "u1" / "chats" / "c2" / "files"
            c1_files.mkdir(parents=True)
            c2_files.mkdir(parents=True)

            try:
                os.symlink(single_target, c1_files / "single_frame.jpg")
                os.symlink(shared_target, c1_files / "shared_frame.jpg")
                os.symlink(shared_target, c2_files / "shared_frame.jpg")
                os.symlink(user_files / "missing_frame.jpg", c1_files / "broken_frame.jpg")
            except OSError as exc:
                self.skipTest(f"Symlinks non supportés sans privilèges sur cet hôte: {exc}")

            stats = migration_004.run(dry_run=False)
            self.assertEqual(stats["chats_scanned"], 2)
            self.assertEqual(stats["symlinks_resolved"], 3)
            self.assertEqual(stats["dead_symlinks_removed"], 1)
            self.assertEqual(stats["user_files_cleaned"], 2)

            c1_single = root / "users" / "u1" / "chats" / "c1" / "browserviews" / "single_frame.jpg"
            c1_shared = root / "users" / "u1" / "chats" / "c1" / "browserviews" / "shared_frame.jpg"
            c2_shared = root / "users" / "u1" / "chats" / "c2" / "browserviews" / "shared_frame.jpg"

            for dst in (c1_single, c1_shared, c2_shared):
                self.assertTrue(dst.is_file())
                self.assertFalse(dst.is_symlink())

            self.assertEqual(c1_single.read_bytes(), b"single-jpg")
            self.assertEqual(c1_shared.read_bytes(), b"shared-jpg")
            self.assertEqual(c2_shared.read_bytes(), b"shared-jpg")

            self.assertFalse((c1_files / "single_frame.jpg").exists())
            self.assertFalse((c1_files / "shared_frame.jpg").exists())
            self.assertFalse((c2_files / "shared_frame.jpg").exists())
            self.assertFalse(os.path.lexists(c1_files / "broken_frame.jpg"))

            self.assertFalse(single_target.exists())
            self.assertFalse(shared_target.exists())

    def test_cleans_identity_db_and_webui_db_residues(self) -> None:
        """Purge les lignes *_frame.jpg de identity.db et webui.db tout en gardant les légitimes."""
        with _TempDataDir() as root:
            identity_db = root / "users" / "u1" / "identity.db"
            _create_echo_resources_db(
                identity_db,
                [
                    {
                        "id": "res-bv",
                        "name": "U_u1_C_c1_T_1_aaa_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.jpg",
                    },
                    {
                        "id": "res-doc",
                        "name": "document.pdf",
                        "resource_type": "file",
                        "status": "ready",
                        "storage_path": "files/document.pdf",
                    },
                ],
            )
            webui_db = root / "webui.db"
            _create_webui_file_db(
                webui_db,
                [
                    ("f-bv", "u1", "U_u1_C_c1_T_1_aaa_frame.jpg", "/files/U_u1_C_c1_T_1_aaa_frame.jpg"),
                    ("f-img", "u1", "photo.png", "/files/photo.png"),
                ],
            )

            stats = migration_004.run(dry_run=False)
            self.assertEqual(stats["identity_rows_cleaned"], 1)
            self.assertEqual(stats["webui_rows_cleaned"], 1)

            id_rows = _fetch_echo_resources(identity_db)
            self.assertEqual(list(id_rows.keys()), ["res-doc"])

            wu_rows = _fetch_webui_files(webui_db)
            self.assertEqual(wu_rows, [("f-img", "u1", "photo.png", "/files/photo.png")])

    def test_idempotence_second_pass_is_noop(self) -> None:
        """Un second run(dry_run=False) retourne tous les compteurs de mutation à 0."""
        with _TempDataDir() as root:
            chat_dir = root / "users" / "u1" / "chats" / "c1"
            chat_files = chat_dir / "files"
            chat_files.mkdir(parents=True)
            (chat_files / "U_u1_C_c1_T_1_aaa_frame.jpg").write_bytes(b"frame")
            (chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4").write_bytes(b"clip")

            _create_echo_resources_db(
                chat_dir / "session.db",
                [
                    {
                        "id": "res-1",
                        "name": "U_u1_C_c1_T_1_aaa_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://example.com"}),
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.jpg",
                    }
                ],
            )
            _create_echo_resources_db(
                root / "users" / "u1" / "identity.db",
                [
                    {
                        "id": "id-1",
                        "name": "U_u1_C_c1_T_1_aaa_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.jpg",
                    }
                ],
            )
            _create_webui_file_db(
                root / "webui.db",
                [
                    ("f-1", "u1", "U_u1_C_c1_T_1_aaa_frame.jpg", "/files/U_u1_C_c1_T_1_aaa_frame.jpg"),
                ],
            )

            first = migration_004.run(dry_run=False)
            self.assertGreater(first["files_moved"], 0)
            self.assertGreater(first["session_rows_updated"], 0)

            second = migration_004.run(dry_run=False)
            self.assertEqual(second["files_moved"], 0)
            self.assertEqual(second["symlinks_resolved"], 0)
            self.assertEqual(second["dead_symlinks_removed"], 0)
            self.assertEqual(second["user_files_cleaned"], 0)
            self.assertEqual(second["session_rows_updated"], 0)
            self.assertEqual(second["identity_rows_cleaned"], 0)
            self.assertEqual(second["webui_rows_cleaned"], 0)


class TestMigration005BrowserviewsPng(unittest.TestCase):
    """Couvre les 3 passes de la migration 005 (PNG/JPG/MP4) et son idempotence."""

    def test_empty_data_dir_returns_zero_stats(self) -> None:
        """DATA_DIR vide (sans users/ ni webui.db) retourne des compteurs à 0."""
        with _TempDataDir():
            stats = migration_005.run(dry_run=False)
            self.assertEqual(
                stats,
                {
                    "dry_run": False,
                    "chats_scanned": 0,
                    "files_moved": 0,
                    "symlinks_resolved": 0,
                    "dead_symlinks_removed": 0,
                    "user_files_cleaned": 0,
                    "session_rows_updated": 0,
                    "identity_rows_cleaned": 0,
                    "webui_rows_cleaned": 0,
                },
            )

    def test_dry_run_makes_no_mutations_on_png_and_jpg(self) -> None:
        """dry_run=True rapporte les compteurs attendus sans aucune mutation disque/SQLite."""
        with _TempDataDir() as root:
            chat_files = root / "users" / "u1" / "chats" / "c1" / "files"
            chat_files.mkdir(parents=True)
            png_file = chat_files / "U_u1_C_c1_T_1_aaa_frame.png"
            jpg_file = chat_files / "U_u1_C_c1_T_2_bbb_frame.jpg"
            clip_file = chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4"
            png_file.write_bytes(b"png-data")
            jpg_file.write_bytes(b"jpg-data")
            clip_file.write_bytes(b"mp4-data")

            user_files = root / "users" / "u1" / "files"
            user_files.mkdir(parents=True)
            user_orphan = user_files / "orphan_user_frame.png"
            user_orphan.write_bytes(b"orphan-png")

            session_db = root / "users" / "u1" / "chats" / "c1" / "session.db"
            _create_echo_resources_db(
                session_db,
                [
                    {
                        "id": "res-png",
                        "name": "U_u1_C_c1_T_1_aaa_frame.png",
                        "resource_type": "media",
                        "status": "indexed",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://example.com"}),
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.png",
                    },
                    {
                        "id": "res-jpg",
                        "name": "U_u1_C_c1_T_2_bbb_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://example.org"}),
                        "storage_path": "files/U_u1_C_c1_T_2_bbb_frame.jpg",
                    },
                ],
            )
            identity_db = root / "users" / "u1" / "identity.db"
            _create_echo_resources_db(
                identity_db,
                [
                    {
                        "id": "id-png",
                        "name": "U_u1_C_c1_T_1_aaa_frame.png",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.png",
                    }
                ],
            )
            webui_db = root / "webui.db"
            _create_webui_file_db(
                webui_db,
                [
                    ("f-png", "u1", "U_u1_C_c1_T_1_aaa_frame.png", "/data/U_u1_C_c1_T_1_aaa_frame.png"),
                ],
            )

            stats = migration_005.run(dry_run=True)
            self.assertTrue(stats["dry_run"])
            self.assertEqual(stats["chats_scanned"], 1)
            self.assertEqual(stats["files_moved"], 3)
            self.assertEqual(stats["user_files_cleaned"], 1)
            self.assertEqual(stats["session_rows_updated"], 2)
            self.assertEqual(stats["identity_rows_cleaned"], 1)
            self.assertEqual(stats["webui_rows_cleaned"], 1)

            self.assertTrue(png_file.is_file())
            self.assertTrue(jpg_file.is_file())
            self.assertTrue(clip_file.is_file())
            self.assertTrue(user_orphan.is_file())
            self.assertFalse((root / "users" / "u1" / "chats" / "c1" / "browserviews").exists())

            session_rows = _fetch_echo_resources(session_db)
            self.assertEqual(session_rows["res-png"]["resource_type"], "media")
            self.assertEqual(session_rows["res-png"]["status"], "indexed")
            self.assertEqual(len(_fetch_echo_resources(identity_db)), 1)
            self.assertEqual(len(_fetch_webui_files(webui_db)), 1)

    def test_migrates_png_and_jpg_files_normalizes_session_db_and_preserves_mime(self) -> None:
        """Déplace PNG/JPG/MP4 vers browserviews/, normalise session.db et déduit le MIME."""
        with _TempDataDir() as root:
            chat_dir = root / "users" / "u1" / "chats" / "c1"
            chat_files = chat_dir / "files"
            chat_files.mkdir(parents=True)

            (chat_files / "U_u1_C_c1_T_1_aaa_frame.png").write_bytes(b"png-1")
            (chat_files / "U_u1_C_c1_T_2_bbb_frame.png").write_bytes(b"png-2")
            (chat_files / "U_u1_C_c1_T_3_ccc_frame.jpg").write_bytes(b"jpg-3")
            (chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4").write_bytes(b"clip-1")
            (chat_files / "notes.txt").write_text("keep-me", encoding="utf-8")

            cloned_path = "/app/backend/data/users/u1/chats/c1/files/U_autre_C_c1_T_1_aaa_frame.png"
            session_db = chat_dir / "session.db"
            _create_echo_resources_db(
                session_db,
                [
                    {
                        "id": "res-cloned-png",
                        "name": "U_u1_C_c1_T_1_aaa_frame.png",
                        "resource_type": "media",
                        "status": "indexed",
                        "mime": "image/png",
                        "metadata": json.dumps({"url": "https://example.com", "action": "goto"}),
                        "storage_path": cloned_path,
                    },
                    {
                        "id": "res-deduce-png",
                        "name": "U_u1_C_c1_T_2_bbb_frame.png",
                        "resource_type": "media",
                        "status": "ready",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://png.example"}),
                        "storage_path": "files/U_u1_C_c1_T_2_bbb_frame.png",
                    },
                    {
                        "id": "res-deduce-jpg",
                        "name": "U_u1_C_c1_T_3_ccc_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://jpg.example"}),
                        "storage_path": "files/U_u1_C_c1_T_3_ccc_frame.jpg",
                    },
                    {
                        "id": "res-retained-status",
                        "name": "U_u1_C_c1_T_4_ddd_frame.png",
                        "resource_type": "media",
                        "status": "retained",
                        "mime": "image/png",
                        "metadata": json.dumps({"url": "https://retained.example"}),
                        "storage_path": "files/U_u1_C_c1_T_4_ddd_frame.png",
                    },
                    {
                        "id": "res-retained-meta",
                        "name": "U_u1_C_c1_T_5_eee_frame.png",
                        "resource_type": "browserview",
                        "status": "ready",
                        "mime": "image/png",
                        "metadata": json.dumps({"retained": True}),
                        "storage_path": "files/U_u1_C_c1_T_5_eee_frame.png",
                    },
                ],
            )

            stats = migration_005.run(dry_run=False)
            self.assertEqual(stats["files_moved"], 4)
            self.assertEqual(stats["session_rows_updated"], 5)

            bv_dir = chat_dir / "browserviews"
            self.assertTrue((bv_dir / "U_u1_C_c1_T_1_aaa_frame.png").is_file())
            self.assertTrue((bv_dir / "U_u1_C_c1_T_2_bbb_frame.png").is_file())
            self.assertTrue((bv_dir / "U_u1_C_c1_T_3_ccc_frame.jpg").is_file())
            self.assertTrue((bv_dir / "U_u1_C_c1_T_1_aaa_clip.mp4").is_file())
            self.assertFalse((chat_files / "U_u1_C_c1_T_1_aaa_frame.png").exists())
            self.assertFalse((chat_files / "U_u1_C_c1_T_2_bbb_frame.png").exists())
            self.assertFalse((chat_files / "U_u1_C_c1_T_3_ccc_frame.jpg").exists())
            self.assertFalse((chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4").exists())

            self.assertTrue((chat_files / "notes.txt").is_file())
            self.assertFalse((bv_dir / "notes.txt").exists())

            rows = _fetch_echo_resources(session_db)
            self.assertEqual(len(rows), 5)

            cloned = rows["res-cloned-png"]
            self.assertEqual(cloned["resource_type"], "browserview")
            self.assertEqual(cloned["status"], "transient")
            self.assertEqual(cloned["mime"], "image/png")
            self.assertEqual(cloned["storage_path"], "browserviews/U_u1_C_c1_T_1_aaa_frame.png")
            cloned_meta = json.loads(cloned["metadata"])
            self.assertIs(cloned_meta["retained"], False)
            self.assertEqual(cloned_meta["kind"], "browser_frame")
            self.assertEqual(cloned_meta["url"], "https://example.com")
            self.assertEqual(cloned_meta["action"], "goto")

            deduced_png = rows["res-deduce-png"]
            self.assertEqual(deduced_png["mime"], "image/png")
            self.assertEqual(deduced_png["status"], "transient")
            self.assertEqual(deduced_png["storage_path"], "browserviews/U_u1_C_c1_T_2_bbb_frame.png")

            deduced_jpg = rows["res-deduce-jpg"]
            self.assertEqual(deduced_jpg["mime"], "image/jpeg")
            self.assertEqual(deduced_jpg["status"], "transient")
            self.assertEqual(deduced_jpg["storage_path"], "browserviews/U_u1_C_c1_T_3_ccc_frame.jpg")

            ret_status = rows["res-retained-status"]
            self.assertEqual(ret_status["resource_type"], "browserview")
            self.assertEqual(ret_status["status"], "retained")
            self.assertIs(json.loads(ret_status["metadata"])["retained"], True)

            ret_meta = rows["res-retained-meta"]
            self.assertEqual(ret_meta["resource_type"], "browserview")
            self.assertEqual(ret_meta["status"], "retained")
            self.assertIs(json.loads(ret_meta["metadata"])["retained"], True)

    def test_cleans_orphan_png_in_user_files(self) -> None:
        """Purge *_frame.png orphelin dans users/u1/files/ tout en préservant avatar.png."""
        with _TempDataDir() as root:
            user_files = root / "users" / "u1" / "files"
            user_files.mkdir(parents=True)
            orphan = user_files / "orphan_frame.png"
            avatar = user_files / "avatar.png"
            orphan.write_bytes(b"orphan-png")
            avatar.write_bytes(b"avatar-png")

            stats = migration_005.run(dry_run=False)
            self.assertGreaterEqual(stats["user_files_cleaned"], 1)
            self.assertFalse(orphan.exists())
            self.assertTrue(avatar.is_file())

    def test_resolves_png_symlinks(self) -> None:
        """Résout les symlinks 001 PNG/JPG multi-chats et supprime les liens morts."""
        with _TempDataDir() as root:
            user_files = root / "users" / "u1" / "files"
            user_files.mkdir(parents=True)
            shared_target = user_files / "shared_frame.png"
            single_target = user_files / "single_frame.jpg"
            avatar = user_files / "avatar.png"
            shared_target.write_bytes(b"shared-png")
            single_target.write_bytes(b"single-jpg")
            avatar.write_bytes(b"avatar-png")

            c1_files = root / "users" / "u1" / "chats" / "c1" / "files"
            c2_files = root / "users" / "u1" / "chats" / "c2" / "files"
            c1_files.mkdir(parents=True)
            c2_files.mkdir(parents=True)

            try:
                os.symlink(single_target, c1_files / "single_frame.jpg")
                os.symlink(shared_target, c1_files / "shared_frame.png")
                os.symlink(shared_target, c2_files / "shared_frame.png")
                os.symlink(user_files / "missing_frame.png", c1_files / "broken_frame.png")
            except OSError as exc:
                self.skipTest(f"Symlinks non supportés sans privilèges sur cet hôte: {exc}")

            stats = migration_005.run(dry_run=False)
            self.assertEqual(stats["chats_scanned"], 2)
            self.assertEqual(stats["symlinks_resolved"], 3)
            self.assertEqual(stats["dead_symlinks_removed"], 1)
            self.assertEqual(stats["user_files_cleaned"], 2)

            c1_single = root / "users" / "u1" / "chats" / "c1" / "browserviews" / "single_frame.jpg"
            c1_shared = root / "users" / "u1" / "chats" / "c1" / "browserviews" / "shared_frame.png"
            c2_shared = root / "users" / "u1" / "chats" / "c2" / "browserviews" / "shared_frame.png"

            for dst in (c1_single, c1_shared, c2_shared):
                self.assertTrue(dst.is_file())
                self.assertFalse(dst.is_symlink())

            self.assertEqual(c1_single.read_bytes(), b"single-jpg")
            self.assertEqual(c1_shared.read_bytes(), b"shared-png")
            self.assertEqual(c2_shared.read_bytes(), b"shared-png")

            self.assertFalse((c1_files / "single_frame.jpg").exists())
            self.assertFalse((c1_files / "shared_frame.png").exists())
            self.assertFalse((c2_files / "shared_frame.png").exists())
            self.assertFalse(os.path.lexists(c1_files / "broken_frame.png"))

            self.assertFalse(single_target.exists())
            self.assertFalse(shared_target.exists())
            self.assertTrue(avatar.is_file())

    def test_cleans_png_residues_in_identity_db_and_webui_db(self) -> None:
        """Purge les lignes *_frame.png et *_frame.jpg de identity.db et webui.db."""
        with _TempDataDir() as root:
            identity_db = root / "users" / "u1" / "identity.db"
            _create_echo_resources_db(
                identity_db,
                [
                    {
                        "id": "res-bv-png",
                        "name": "U_u1_C_c1_T_1_aaa_frame.png",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.png",
                    },
                    {
                        "id": "res-bv-jpg",
                        "name": "U_u1_C_c1_T_2_bbb_frame.jpg",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_2_bbb_frame.jpg",
                    },
                    {
                        "id": "res-doc",
                        "name": "document.pdf",
                        "resource_type": "file",
                        "status": "ready",
                        "storage_path": "files/document.pdf",
                    },
                ],
            )
            webui_db = root / "webui.db"
            _create_webui_file_db(
                webui_db,
                [
                    ("f-bv-jpg", "u1", "U_u1_C_c1_T_2_bbb_frame.jpg", "/files/U_u1_C_c1_T_2_bbb_frame.jpg"),
                    ("f-bv-png", "u1", "U_u1_C_c1_T_1_aaa_frame.png", "/files/U_u1_C_c1_T_1_aaa_frame.png"),
                    ("f-img", "u1", "photo.png", "/files/photo.png"),
                ],
            )

            stats = migration_005.run(dry_run=False)
            self.assertEqual(stats["identity_rows_cleaned"], 2)
            self.assertEqual(stats["webui_rows_cleaned"], 2)

            id_rows = _fetch_echo_resources(identity_db)
            self.assertEqual(list(id_rows.keys()), ["res-doc"])

            wu_rows = _fetch_webui_files(webui_db)
            self.assertEqual(wu_rows, [("f-img", "u1", "photo.png", "/files/photo.png")])

    def test_idempotence_second_pass_is_noop(self) -> None:
        """Un second run(dry_run=False) retourne tous les compteurs de mutation à 0."""
        with _TempDataDir() as root:
            chat_dir = root / "users" / "u1" / "chats" / "c1"
            chat_files = chat_dir / "files"
            chat_files.mkdir(parents=True)
            (chat_files / "U_u1_C_c1_T_1_aaa_frame.png").write_bytes(b"frame-png")
            (chat_files / "U_u1_C_c1_T_2_bbb_frame.jpg").write_bytes(b"frame-jpg")
            (chat_files / "U_u1_C_c1_T_1_aaa_clip.mp4").write_bytes(b"clip")

            user_files = root / "users" / "u1" / "files"
            user_files.mkdir(parents=True)
            (user_files / "orphan_frame.png").write_bytes(b"orphan")

            _create_echo_resources_db(
                chat_dir / "session.db",
                [
                    {
                        "id": "res-1",
                        "name": "U_u1_C_c1_T_1_aaa_frame.png",
                        "resource_type": "media",
                        "status": "indexed",
                        "mime": "",
                        "metadata": json.dumps({"url": "https://example.com"}),
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.png",
                    }
                ],
            )
            _create_echo_resources_db(
                root / "users" / "u1" / "identity.db",
                [
                    {
                        "id": "id-1",
                        "name": "U_u1_C_c1_T_1_aaa_frame.png",
                        "resource_type": "media",
                        "status": "ready",
                        "storage_path": "files/U_u1_C_c1_T_1_aaa_frame.png",
                    }
                ],
            )
            _create_webui_file_db(
                root / "webui.db",
                [
                    ("f-1", "u1", "U_u1_C_c1_T_1_aaa_frame.png", "/files/U_u1_C_c1_T_1_aaa_frame.png"),
                ],
            )

            first = migration_005.run(dry_run=False)
            self.assertGreater(first["files_moved"], 0)
            self.assertGreater(first["user_files_cleaned"], 0)
            self.assertGreater(first["session_rows_updated"], 0)

            second = migration_005.run(dry_run=False)
            self.assertEqual(second["files_moved"], 0)
            self.assertEqual(second["symlinks_resolved"], 0)
            self.assertEqual(second["dead_symlinks_removed"], 0)
            self.assertEqual(second["user_files_cleaned"], 0)
            self.assertEqual(second["session_rows_updated"], 0)
            self.assertEqual(second["identity_rows_cleaned"], 0)
            self.assertEqual(second["webui_rows_cleaned"], 0)


if __name__ == "__main__":
    unittest.main()
