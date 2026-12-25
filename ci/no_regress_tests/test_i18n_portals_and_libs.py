# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires d'intégration i18n Lot 3 (portails, libs, compaction, BunkerWeb)."""

from __future__ import annotations

import html as html_lib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import flask
import jinja2
import yaml

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_constants  # noqa: E402
import echo_core  # noqa: E402
import echo_gemini_client  # noqa: E402
import echo_i18n  # noqa: E402
import echo_pkce_server  # noqa: E402
import echo_ui  # noqa: E402
from engines.helpers import format_quota_reset_time  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    echo_i18n.reload_catalogs()
    _ISOLATION_GUARD.restore()


def _make_i18n_ctx(lang: str) -> dict:
    return {
        "lang": lang,
        "bcp47": echo_i18n.BCP47_BY_LANG.get(lang, "en-US"),
        "t": lambda key, **kw: echo_i18n.t(key, lang, **kw),
        "supported_langs": echo_i18n.SUPPORTED_LANGS,
        "lang_labels": echo_i18n.LANG_LABELS,
        "echo_cookie_domain": "",
        "echo_locale_cookie": echo_i18n.ECHO_LOCALE_COOKIE_NAME,
        "js_i18n": {},
        "vendor_asset_tags": lambda *keys: "",
    }


from _test_stubs import load_module_from_path as _shared_load_module_from_path  # noqa: E402


def _load_module_from_path(name: str, file_path: Path):
    return _shared_load_module_from_path(name, file_path, cache=False)


@contextmanager
def _load_auth_server(db_path: Path):
    """Charge 24-docker-echo-auth-manager/auth_server.py sur un DB_PATH isolé."""
    auth_dir = REPO_ROOT / "24-docker-echo-auth-manager"
    passlib_mod = types.ModuleType("passlib")
    passlib_hash_mod = types.ModuleType("passlib.hash")
    passlib_hash_mod.argon2 = SimpleNamespace(  # type: ignore[attr-defined]
        hash=lambda p: f"argon2:{p}",
        verify=lambda p, h: h == f"argon2:{p}",
    )
    pyotp_mod = types.ModuleType("pyotp")
    pyotp_mod.random_base32 = lambda: "JBSWY3DPEHPK3PXP"  # type: ignore[attr-defined]
    pyotp_mod.TOTP = lambda secret: SimpleNamespace(  # type: ignore[attr-defined]
        verify=lambda code, valid_window=1: True,
        provisioning_uri=lambda name, issuer_name: f"otpauth://totp/{name}",
    )
    qrcode_mod = types.ModuleType("qrcode")
    qrcode_mod.QRCode = mock.MagicMock()  # type: ignore[attr-defined]

    prev_cwd = os.getcwd()
    stubs = {
        "passlib": passlib_mod,
        "passlib.hash": passlib_hash_mod,
        "pyotp": pyotp_mod,
        "qrcode": qrcode_mod,
    }
    try:
        os.chdir(auth_dir)
        with mock.patch.dict(sys.modules, stubs), mock.patch.dict(
            os.environ,
            {
                "AUTH_DB_PATH": str(db_path),
                "AUTH_SETTINGS_PATH": str(db_path.parent / "auth-settings.json"),
                "ECHO_AUTH_ENCRYPTION_KEY": "0" * 64,
            },
            clear=False,
        ):
            mod = _load_module_from_path(
                "echo_test_auth_server", auth_dir / "auth_server.py"
            )
            yield mod
    finally:
        os.chdir(prev_cwd)
        sys.modules.pop("echo_test_auth_server", None)


class TestResolveBackendLang(unittest.TestCase):
    """Vérifie resolve_backend_lang et LANG_LABELS dans echo_i18n."""

    def test_lang_labels_complete(self) -> None:
        self.assertEqual(
            set(echo_i18n.LANG_LABELS.keys()),
            {"fr", "en", "es", "de", "it", "pt"},
        )
        self.assertEqual(echo_i18n.LANG_LABELS["fr"], "Français")
        self.assertEqual(echo_i18n.LANG_LABELS["en"], "English")
        self.assertEqual(echo_i18n.LANG_LABELS["es"], "Español")
        self.assertEqual(echo_i18n.LANG_LABELS["de"], "Deutsch")
        self.assertEqual(echo_i18n.LANG_LABELS["it"], "Italiano")
        self.assertEqual(echo_i18n.LANG_LABELS["pt"], "Português")

    def test_priority_order(self) -> None:
        class _FakeStateMgr:
            def __init__(self, uid: str) -> None:
                self.uid = uid

            def get_setting(self, key: str) -> str:
                return "it-IT" if key == "user_locale" else ""

        fake_mod = types.ModuleType("echo_state_manager")
        fake_mod.EchoStateManager = _FakeStateMgr  # type: ignore[attr-defined]

        with mock.patch.dict(
            sys.modules, {"echo_state_manager": fake_mod}
        ), mock.patch.dict(
            os.environ, {"ECHO_DEFAULT_LOCALE": "pt-PT"}, clear=False
        ):
            # 1. meta_vars prime sur cookie, header, DB, env
            req_meta = SimpleNamespace(
                cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "de-DE"},
                headers={"Accept-Language": "fr-FR"},
            )
            self.assertEqual(
                echo_i18n.resolve_backend_lang(
                    request=req_meta,
                    user_id="u1",
                    meta_vars={"{{USER_LANGUAGE}}": "es-ES"},
                ),
                "es",
            )

            # 2. Cookie prime sur Accept-Language, DB, env
            req_cookie = SimpleNamespace(
                cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "de-DE"},
                headers={"Accept-Language": "fr-FR"},
            )
            self.assertEqual(
                echo_i18n.resolve_backend_lang(
                    request=req_cookie,
                    user_id="u1",
                    meta_vars={"{{USER_LANGUAGE}}": "Unknown"},
                ),
                "de",
            )

            # 3. Accept-Language prime sur DB, env
            req_hdr = SimpleNamespace(
                cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "zz"},
                headers={"Accept-Language": "fr-CA,fr;q=0.9,en;q=0.8"},
            )
            self.assertEqual(
                echo_i18n.resolve_backend_lang(
                    request=req_hdr,
                    user_id="u1",
                    meta_vars=None,
                ),
                "fr",
            )

            # 4. EchoStateManager.get_setting("user_locale") prime sur env
            req_empty = SimpleNamespace(
                cookies={},
                headers={"Accept-Language": "ja-JP"},
            )
            self.assertEqual(
                echo_i18n.resolve_backend_lang(
                    request=req_empty,
                    user_id="u1",
                    meta_vars={"{{USER_LANGUAGE}}": "Unknown"},
                ),
                "it",
            )

            # 5. Repli ECHO_DEFAULT_LOCALE
            self.assertEqual(
                echo_i18n.resolve_backend_lang(
                    request=None,
                    user_id=None,
                    meta_vars={"{{USER_LANGUAGE}}": "none"},
                ),
                "pt",
            )


class TestAuthDbMigration(unittest.TestCase):
    """Vérifie la migration idempotente sec_q_* dans auth_server.init_db()."""

    def test_security_question_migration_and_idempotency(self) -> None:
        legacy_rows = [
            (
                "u1@example.com",
                "Quel est le nom de votre premier animal de compagnie ?",
                "sec_q_pet",
                "hash_pet_abc123",
            ),
            (
                "u2@example.com",
                "Dans quelle ville êtes-vous né(e) ?",
                "sec_q_birth_city",
                "hash_city_def456",
            ),
            (
                "u3@example.com",
                "Quel est le nom de jeune fille de votre mère ?",
                "sec_q_mother_maiden",
                "hash_maiden_ghi789",
            ),
            (
                "u4@example.com",
                "Quel était le modèle de votre première voiture ?",
                "sec_q_first_car",
                "hash_car_jkl012",
            ),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "auth.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE users (
                    email TEXT PRIMARY KEY,
                    name TEXT,
                    pass_hash TEXT,
                    totp_secret TEXT,
                    security_question TEXT,
                    security_answer_hash TEXT,
                    must_enroll INTEGER DEFAULT 1
                )
                """
            )
            for email, old_q, _new_q, ans_hash in legacy_rows:
                conn.execute(
                    "INSERT INTO users (email, name, pass_hash, totp_secret, security_question, security_answer_hash, must_enroll) "
                    "VALUES (?, ?, 'p', 't', ?, ?, 0)",
                    (email, email, old_q, ans_hash),
                )
            conn.commit()
            conn.close()

            with _load_auth_server(db_path) as auth_mod:
                # init_db() a déjà tourné à l'import ; vérifions l'état migré
                def _read_rows() -> dict[str, tuple[str, str]]:
                    c = sqlite3.connect(db_path)
                    try:
                        return {
                            r[0]: (r[1], r[2])
                            for r in c.execute(
                                "SELECT email, security_question, security_answer_hash FROM users"
                            ).fetchall()
                        }
                    finally:
                        c.close()

                after_first = _read_rows()
                for email, _old_q, new_q, ans_hash in legacy_rows:
                    self.assertEqual(after_first[email], (new_q, ans_hash))

                # 2ème appel idempotent
                auth_mod.init_db()
                after_second = _read_rows()
                self.assertEqual(after_second, after_first)

                # Vérification _resolve_security_question
                self.assertEqual(
                    auth_mod._resolve_security_question("sec_q_pet", "en"),
                    echo_i18n.t("echo.auth.question.sec_q_pet", "en"),
                )


class TestPortalTemplatesI18n(unittest.TestCase):
    """Vérifie le rendu Jinja2 et le sélecteur echo_locale sur les 3 portails."""

    def test_auth_manager_templates(self) -> None:
        tpl_dir = REPO_ROOT / "24-docker-echo-auth-manager" / "templates"
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(tpl_dir)))
        env.filters["tojson"] = lambda val: json.dumps(val)
        env.filters["urlencode"] = lambda val: str(val)

        for lang in ("fr", "en", "es"):
            ctx = _make_i18n_ctx(lang)
            ctx.update(
                {
                    "error": None,
                    "success": None,
                    "next": "/",
                    "email_prefill": "",
                    "attempts_remaining": None,
                    "max_attempts": 5,
                    "retry_delay_sec": 5,
                    "sanction_label": "cooldown",
                    "untrusted_timeout": 24,
                    "trusted_timeout": 2160,
                    "cooldown_sec": 0,
                    "lockout_sec": 0,
                }
            )
            login_html = env.get_template("login.html").render(**ctx)
            self.assertIn(f'<html lang="{lang}">', login_html)
            if lang != "fr":
                self.assertNotIn('lang="fr"', login_html)
            self.assertIn('id="echo-lang-select"', login_html)
            self.assertIn("setEchoLocale(", login_html)
            self.assertIn(echo_i18n.t("echo.auth.login.submit", lang), login_html)
            self.assertNotIn("split(' + k + ')", login_html)
            self.assertIn("split('{' + '{' + k + '}' + '}')", login_html)

            enroll_ctx = dict(ctx)
            enroll_ctx.update(
                {
                    "email": "u@example.com",
                    "totp_secret": "SECRET",
                    "name": "",
                    "gender": "X",
                    "pwd_min_length": 12,
                    "pwd_require_upper": True,
                    "pwd_require_lower": True,
                    "pwd_require_digit": True,
                    "pwd_require_special": True,
                    "qr_code_b64": "data:image/png;base64,AA==",
                }
            )
            enroll_html = env.get_template("enroll.html").render(**enroll_ctx)
            self.assertIn(f'<html lang="{lang}">', enroll_html)
            for code in (
                "sec_q_pet",
                "sec_q_birth_city",
                "sec_q_mother_maiden",
                "sec_q_first_car",
            ):
                self.assertIn(f'value="{code}"', enroll_html)
                self.assertIn(
                    echo_i18n.t(f"echo.auth.question.{code}", lang), enroll_html
                )

            rec_ctx = dict(ctx)
            rec_ctx.update(
                {
                    "email": "u@example.com",
                    "question": echo_i18n.t("echo.auth.question.sec_q_pet", lang),
                }
            )
            rec_html = env.get_template("recovery.html").render(**rec_ctx)
            self.assertIn(f'<html lang="{lang}">', rec_html)
            self.assertIn(
                echo_i18n.t("echo.auth.question.sec_q_pet", lang), rec_html
            )
            self.assertIn(echo_i18n.t("echo.auth.recovery.submit", lang), rec_html)

    def test_admin_manager_templates(self) -> None:
        tpl_mod = _load_module_from_path(
            "echo_test_admin_tpl",
            REPO_ROOT / "20-docker-admin-manager" / "templates" / "templates.py",
        )
        try:
            app = flask.Flask(__name__)
            app.secret_key = "test-secret"

            for lang in ("fr", "en", "es"):
                ctx = _make_i18n_ctx(lang)
                with app.test_request_context("/"):
                    login_html = flask.render_template_string(
                        tpl_mod.HTML_LOGIN, **ctx
                    )
                self.assertIn(f'<html lang="{lang}"', login_html)
                if lang != "fr":
                    self.assertNotIn('lang="fr"', login_html)
                self.assertIn('id="echo-lang-select"', login_html)
                self.assertIn("setEchoLocale(", login_html)
                self.assertIn(
                    echo_i18n.t("echo.portal.admin.login.submit", lang), login_html
                )

                dash_ctx = dict(ctx)
                dash_ctx.update(
                    {
                        "version": "6.37.0.1",
                        "user": "admin",
                        "has_sftp_pass": False,
                        "history": [],
                        "rclone_remotes": [],
                        "server_time_iso": "2026-12-07T12:00:00",
                        "secrets_meta": {
                            "has_backup_key": True,
                            "backup_key_fp": "abcdef1234",
                            "has_admin_pwd": True,
                        },
                        "storage_stats": {
                            "owui_sessions": 2,
                            "real_sessions": 2,
                            "vault": {"size_fmt": "10 MB"},
                            "uploads": {"size_fmt": "0 B"},
                            "backup_size": "5 MB",
                        },
                        "maint": {
                            "memory_ttl": {
                                "lvl1": 30,
                                "lvl2": 90,
                                "lvl3": 180,
                                "lvl4": 365,
                                "lvl5": 3650,
                            },
                            "cleanup_hour": "03:00",
                            "consolidation": {
                                "trigger_threshold": 20,
                                "min_cluster_size": 3,
                                "similarity_threshold": 0.75,
                            },
                            "purge_orphaned_chats": True,
                            "purge_dead_branches": True,
                            "purge_orphaned_users": False,
                        },
                        "settings": {
                            "auto_backup": False,
                            "interval_days": 1,
                            "backup_time": "02:00",
                            "cleanup_mode": "count",
                            "cleanup_value": 7,
                            "ext_mode": "local",
                            "sftp_host": "",
                            "sftp_port": "22",
                            "sftp_user": "",
                            "sftp_path": "",
                            "rclone_remote": "",
                            "ext_cleanup_mode": "count",
                            "ext_cleanup_value": 7,
                        },
                        "auth_settings": {
                            "pwd_min_length": 12,
                            "pwd_require_upper": True,
                            "pwd_require_lower": True,
                            "pwd_require_digit": True,
                            "pwd_require_special": True,
                            "session_timeout": 720,
                            "temp_pass_hours": 24,
                            "totp_tolerance": 1,
                        },
                    }
                )
                with app.test_request_context("/"):
                    dash_html = flask.render_template_string(
                        tpl_mod.HTML_DASHBOARD, **dash_ctx
                    )
                self.assertIn(f'<html lang="{lang}"', dash_html)
                if lang != "fr":
                    self.assertNotIn('lang="fr"', dash_html)
                self.assertIn('id="echo-lang-select"', dash_html)
                self.assertIn("setEchoLocale(", dash_html)
                self.assertIn(
                    html_lib.escape(
                        echo_i18n.t("echo.portal.admin.tab.identity", lang)
                    ),
                    dash_html,
                )
                self.assertNotIn("split(' + k + ')", dash_html)
                self.assertIn("split('{' + '{' + k + '}' + '}')", dash_html)
        finally:
            sys.modules.pop("echo_test_admin_tpl", None)

    def test_user_manager_templates(self) -> None:
        tpl_path = REPO_ROOT / "27-docker-user-manager" / "templates" / "templates.py"
        raw_tpl = tpl_path.read_text(encoding="utf-8")
        self.assertNotIn(".toLocaleTimeString('fr-FR')", raw_tpl)
        self.assertNotIn('.toLocaleTimeString("fr-FR")', raw_tpl)

        tpl_mod = _load_module_from_path("echo_test_user_tpl", tpl_path)
        try:
            app = flask.Flask(__name__)
            app.secret_key = "test-secret"

            for lang in ("fr", "en", "es"):
                ctx = _make_i18n_ctx(lang)
                ctx.update(
                    {
                        "version": "6.37.0.1",
                        "domain": "echo.local",
                        "user_email": "alice@example.com",
                        "user_id": "uid-1",
                        "display_name": "Alice",
                        "user_gender": "F",
                        "user_role": "user",
                        "has_totp": True,
                        "server_time_iso": "2026-12-07T12:00:00",
                        "stats": {
                            "profile_size_fmt": "12 MB",
                            "chats_size_fmt": "4 MB",
                            "files_size_fmt": "4 MB",
                            "skills_size_fmt": "2 MB",
                            "codex_size_fmt": "2 MB",
                            "chat_count": 3,
                            "session_db_count": 3,
                            "qdrant_meta_count": 10,
                            "qdrant_rag_count": 20,
                            "qdrant_total_count": 30,
                            "active_sessions_count": 1,
                            "current_session": {
                                "is_trusted": True,
                                "expires_at": 0,
                                "expires_dt": "",
                                "time_remaining_sec": None,
                            },
                        },
                        "auth_settings": {
                            "pwd_min_length": 12,
                            "pwd_require_upper": True,
                            "pwd_require_lower": True,
                            "pwd_require_digit": True,
                            "pwd_require_special": True,
                        },
                    }
                )
                with app.test_request_context("/"):
                    html = flask.render_template_string(
                        tpl_mod.HTML_USER_DASHBOARD, **ctx
                    )
                self.assertIn(f'<html lang="{lang}"', html)
                if lang != "fr":
                    self.assertNotIn('lang="fr"', html)
                self.assertIn('id="echo-lang-select"', html)
                self.assertIn("setEchoLocale(", html)
                self.assertIn(
                    echo_i18n.t("echo.portal.user.danger.delete_btn", lang), html
                )
                self.assertNotIn("split(' + k + ')", html)
                self.assertIn("split('{' + '{' + k + '}' + '}')", html)
        finally:
            sys.modules.pop("echo_test_user_tpl", None)


class TestBackendAndLibsI18n(unittest.TestCase):
    """Vérifie la localisation des libs backend (PKCE, UI, Core, Gemini, Auth, HTTP)."""

    def test_pkce_server_accept_language(self) -> None:
        srv = echo_pkce_server.EchoPKCECallbackServer()
        srv._expected_state = "valid-state"
        srv._code_queue = mock.MagicMock()

        for lang in ("en", "es", "de"):
            raw_req = (
                "GET /callback?code=4/abc&state=valid-state HTTP/1.1\r\n"
                f"Accept-Language: {lang}\r\n\r\n"
            )
            body, status_line = srv._parse_request(
                "GET /callback?code=4/abc&state=valid-state HTTP/1.1",
                raw_request=raw_req,
            )
            self.assertEqual(status_line, "200 OK")
            decoded = body.decode("utf-8")
            self.assertIn(f'<html lang="{lang}">', decoded)
            self.assertIn(
                echo_i18n.t("echo.lib.pkce.auth_granted_title", lang), decoded
            )

        err_req = (
            "GET /callback?code=4/abc&state=bad HTTP/1.1\r\n"
            "Accept-Language: it-IT\r\n\r\n"
        )
        body_err, status_err = srv._parse_request(
            "GET /callback?code=4/abc&state=bad HTTP/1.1",
            raw_request=err_req,
        )
        self.assertEqual(status_err, "400 Bad Request")
        self.assertIn(
            echo_i18n.t("echo.lib.pkce.invalid_session_title", "it"),
            body_err.decode("utf-8"),
        )

    def test_echo_ui_localized_outputs(self) -> None:
        for lang in ("en", "de"):
            img_resp = echo_ui.EchoUI.image_viewer(
                "https://example.com/a.png", lang=lang
            )
            img_html = img_resp.body.decode("utf-8")
            self.assertIn(
                echo_i18n.t("echo.lib.ui.image_preview_title", lang), img_html
            )
            self.assertIn(echo_i18n.t("echo.lib.ui.fullscreen", lang), img_html)

            map_resp = echo_ui.EchoUI.map_viewer("Paris", lang=lang)
            map_html = map_resp.body.decode("utf-8")
            self.assertIn(echo_i18n.t("echo.lib.ui.map_title", lang), map_html)
            self.assertIn(echo_i18n.t("echo.lib.ui.maps_explorer", lang), map_html)

            self.assertFalse(hasattr(echo_ui.EchoUI, "get_print_isolation_js"))
            self.assertTrue(
                echo_i18n.t("echo.lib.ui.print_container_not_found", lang)
            )

    def test_compaction_engine_reasons_localized(self) -> None:
        min_req = echo_constants.COMPACTION_MIN_TURNS_REQUIRED
        for lang in ("en", "es", "de"):
            plan_empty = echo_core.EchoCompactionEngine.compute_adaptive_pivot(
                turns=[], existing_checkpoint=None, lang=lang
            )
            self.assertFalse(plan_empty["eligible"])
            self.assertEqual(
                plan_empty["reason"],
                echo_i18n.t(
                    "echo.lib.core.compaction_no_new_turns",
                    lang,
                    total_turns=0,
                    old_pivot_idx=0,
                    min_required=min_req,
                ),
            )

            turns = [{"tokens_est": 50} for _ in range(10)]
            plan_ok = echo_core.EchoCompactionEngine.compute_adaptive_pivot(
                turns=turns,
                existing_checkpoint={"pivot_turn_idx": 2},
                lang=lang,
            )
            self.assertFalse(plan_ok["eligible"])
            self.assertIn(
                echo_i18n.t("echo.lib.core.compaction_budget_ok", lang, uncompacted_tokens=400, kept_budget_tokens=0).split("(")[0].strip(),
                plan_ok["reason"],
            )

    def test_describe_empty_llm_response_localized(self) -> None:
        res_en = echo_gemini_client.describe_empty_llm_response(None, lang="en")
        self.assertEqual(
            res_en["summary"],
            echo_i18n.t("echo.lib.gemini.empty_response", "en"),
        )
        res_es = echo_gemini_client.describe_empty_llm_response(None, lang="es")
        self.assertEqual(
            res_es["summary"],
            echo_i18n.t("echo.lib.gemini.empty_response", "es"),
        )

    def test_format_quota_reset_time_localized(self) -> None:
        now = datetime.now(timezone.utc)
        soon_iso = (now - timedelta(seconds=5)).isoformat()
        self.assertEqual(
            format_quota_reset_time(soon_iso, lang="en"),
            "Imminent",
        )
        self.assertEqual(
            format_quota_reset_time(soon_iso, lang="es"),
            "Inminente",
        )

        far_iso = (now + timedelta(days=2, hours=3)).isoformat()
        res_en = format_quota_reset_time(far_iso, lang="en")
        res_de = format_quota_reset_time(far_iso, lang="de")
        self.assertIn("d ", res_en)
        self.assertIn("T ", res_de)

    def test_http_utils_resolve_api_lang(self) -> None:
        owui = types.ModuleType("open_webui")
        owui_consts = types.ModuleType("open_webui.constants")
        owui_consts.ERROR_MESSAGES = SimpleNamespace(ACCESS_PROHIBITED="Forbidden")  # type: ignore[attr-defined]
        owui_env = types.ModuleType("open_webui.env")
        owui_env.WEBUI_AUTH_TRUSTED_EMAIL_HEADER = ""  # type: ignore[attr-defined]
        owui_utils = types.ModuleType("open_webui.utils")
        owui_auth = types.ModuleType("open_webui.utils.auth")
        owui_auth.VERIFIED_USER_ROLES = {"user", "admin"}  # type: ignore[attr-defined]
        owui_auth.bearer_security = None  # type: ignore[attr-defined]
        owui_auth.get_current_user = None  # type: ignore[attr-defined]
        owui_auth.get_verified_user = None  # type: ignore[attr-defined]
        owui_auth.get_verified_user_by_token = None  # type: ignore[attr-defined]
        owui_echo = types.ModuleType("open_webui.echo")
        owui_runtime = types.ModuleType("open_webui.echo.runtime")
        owui_runtime.ensure_echo_sys_path = lambda: None  # type: ignore[attr-defined]

        stubs = {
            "open_webui": owui,
            "open_webui.constants": owui_consts,
            "open_webui.env": owui_env,
            "open_webui.utils": owui_utils,
            "open_webui.utils.auth": owui_auth,
            "open_webui.echo": owui_echo,
            "open_webui.echo.runtime": owui_runtime,
        }
        http_utils_path = (
            REPO_ROOT
            / "16-docker-echo-webui"
            / "backend"
            / "open_webui"
            / "echo"
            / "http_utils.py"
        )
        with mock.patch.dict(sys.modules, stubs):
            try:
                http_utils = _load_module_from_path(
                    "echo_test_http_utils", http_utils_path
                )
                req_cookie = SimpleNamespace(
                    cookies={echo_i18n.ECHO_LOCALE_COOKIE_NAME: "de"},
                    headers={"Accept-Language": "fr-FR"},
                )
                self.assertEqual(http_utils.resolve_api_lang(req_cookie), "de")

                req_hdr = SimpleNamespace(
                    cookies={},
                    headers={"Accept-Language": "es-ES,es;q=0.9"},
                )
                self.assertEqual(http_utils.resolve_api_lang(req_hdr), "es")

                with mock.patch.object(
                    echo_i18n, "resolve_user_locale_tz", return_value=("it-IT", "UTC")
                ):
                    self.assertEqual(
                        http_utils.resolve_api_lang(
                            None, SimpleNamespace(id="u42")
                        ),
                        "it",
                    )
            finally:
                sys.modules.pop("echo_test_http_utils", None)


class TestBunkerWebConfigsI18n(unittest.TestCase):
    """Vérifie la validité YAML et la neutralité anglaise de BunkerWeb."""

    def test_stack_and_bunkerweb_yml(self) -> None:
        for rel in (
            "01-config/stack-echo.yml",
            "01-config/bunkerweb-stack.yml",
        ):
            path = REPO_ROOT / rel
            text = path.read_text(encoding="utf-8")
            parsed = yaml.safe_load(text)
            self.assertIsInstance(parsed, dict, f"YAML invalide : {rel}")

            self.assertNotIn("Action bloquée par le pare-feu", text)
            self.assertNotIn("Trop de requêtes", text)
            self.assertNotIn("temporairement indisponible", text)
            self.assertIn("Action blocked by firewall", text)
            self.assertIn("Too many requests", text)

        stack_text = (REPO_ROOT / "01-config" / "stack-echo.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "The application backend is temporarily unavailable.", stack_text
        )


if __name__ == "__main__":
    unittest.main()
