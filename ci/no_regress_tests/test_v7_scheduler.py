# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 ECHO Framework Contributors
"""
version: 7.0.0.1
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-08 (D2/SD2.4) — Suite anti-régression Clean Room complète pour 14-owui-libs/echo_scheduler.py (RRULE/CRON ZoneInfo, FIFO, coalescing, TTL 3h, cibles chat/persistent/existing/channel 1A+2A, _check_calendar_alerts, gardes AST/FIFO anti-fragile).
"""

from __future__ import annotations

import ast
import asyncio
import datetime
import json
import os
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from zoneinfo import ZoneInfo

from _test_isolation import ModuleIsolationGuard, REPO_ROOT

LIBS_DIR = REPO_ROOT / "14-owui-libs"
SCHEDULER_PATH = LIBS_DIR / "echo_scheduler.py"
TEST_PATH = REPO_ROOT / "ci" / "no_regress_tests" / "test_v7_scheduler.py"
AUDIT_PATH = REPO_ROOT / "ci" / "audit_kiss_ssot.py"

V7_VERSION_RE = re.compile(r"^7\.0\.0\.\d+$")
VERSION_LINE_RE = re.compile(r"(?m)^version:\s*([^\s]+)\s*$")
HIST_ENTRY_RE = re.compile(r"^#\s*(\d+\.\d+\.\d+\.\d+):")

FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        "open_webui",
        "sqlalchemy",
        "redis",
        "socketio",
        "python_socketio",
        "langchain",
        "langchain_core",
    }
)

EXPECTED_TOP_LEVEL_CONSTANTS = (
    "NS_PER_SECOND",
    "NS_PER_MINUTE",
    "SCHEDULER_POLL_INTERVAL",
    "TIMER_POLL_INTERVAL",
    "CALENDAR_ALERT_LOOKAHEAD_MINUTES",
    "RRULE_TIMEOUT_SECONDS",
    "CALENDAR_EXPAND_MAX_INSTANCES",
    "AUTOMATION_QUEUE_MAX_WAIT_SEC",
    "AUTOMATION_JWT_TOKEN_TYPE",
    "AUTOMATION_TARGET_CHAT",
    "AUTOMATION_TARGET_NEW_CHAT",
    "AUTOMATION_TARGET_EXISTING_CHAT",
    "AUTOMATION_TARGET_PERSISTENT_CHAT",
    "AUTOMATION_TARGET_CHANNEL",
    "CALENDAR_ALERT_EVENT_TYPE",
    "AUTOMATION_FAILED_EVENT_TYPE",
)

_ISOLATION_GUARD = ModuleIsolationGuard()
echo_scheduler: Any = None
echo_host_store: Any = None
echo_channels: Any = None
echo_constants: Any = None
echo_paths: Any = None
echo_turn_engine: Any = None
echo_window_manager: Any = None


def setUpModule() -> None:
    global echo_scheduler, echo_host_store, echo_channels, echo_constants
    global echo_paths, echo_turn_engine, echo_window_manager
    _ISOLATION_GUARD.snapshot()
    libs_str = str(LIBS_DIR)
    if libs_str not in sys.path:
        sys.path.insert(0, libs_str)

    import echo_channels as _ch
    import echo_constants as _const
    import echo_host_store as _hs
    import echo_paths as _ep
    import echo_scheduler as _sched
    import echo_turn_engine as _te
    import echo_window_manager as _wm

    echo_channels = _ch
    echo_constants = _const
    echo_host_store = _hs
    echo_paths = _ep
    echo_scheduler = _sched
    echo_turn_engine = _te
    echo_window_manager = _wm


def tearDownModule() -> None:
    if echo_scheduler is not None:
        echo_scheduler.register_channel_automation_runner(None)
    if echo_turn_engine is not None:
        echo_turn_engine.register_post_turn_drain_hook(None)
    if echo_host_store is not None:
        echo_host_store.HostRuntime.reset()
    _ISOLATION_GUARD.restore()


def _extract_history_versions(text: str) -> list[str]:
    lines = text.splitlines()
    in_hist = False
    versions: list[str] = []
    for line in lines:
        stripped = line.strip()
        if "Historique des versions" in stripped:
            in_hist = True
            continue
        if in_hist:
            m = HIST_ENTRY_RE.match(stripped)
            if m:
                versions.append(m.group(1))
            elif stripped and not stripped.startswith("#"):
                break
    return versions


def _drain_queue_nowait(q: asyncio.Queue) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        try:
            item = q.get_nowait()
        except asyncio.QueueEmpty:
            break
        if isinstance(item, dict):
            items.append(item)
    return items


class _BaseSchedulerDbTestCase(unittest.IsolatedAsyncioTestCase):
    """Base isolant une vraie SQLite WAL webui.db + EchoWindowManager par test."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmpdir.name)
        self.db_path = self.data_dir / "webui.db"
        self._env_patcher = mock.patch.dict(
            os.environ,
            {
                "DATA_DIR": str(self.data_dir),
                "ECHO_WEBUI_DB_PATH": str(self.db_path),
            },
            clear=False,
        )
        self._env_patcher.start()
        echo_host_store.ensure_webui_db_schema(str(self.db_path))
        echo_host_store.HostRuntime.reset()
        echo_host_store.HostConfig.configure(
            defaults={
                "automations.enable": True,
                "calendar.enable": True,
                "notifications.enable": True,
                "web.search.enable": False,
                "memories.enable": False,
                "user.permissions.features.automations": True,
            },
            enable_persistent=True,
        )
        echo_scheduler.register_channel_automation_runner(None)
        echo_turn_engine.register_post_turn_drain_hook(None)
        echo_scheduler._draining_chats.clear()
        echo_turn_engine.get_turn_registry().reset()
        self.wm = echo_window_manager.get_window_manager()
        self._subscriptions: list[tuple[str, str]] = []

    def tearDown(self) -> None:
        for uid, cid in self._subscriptions:
            self.wm.unsubscribe(uid, cid)
        echo_scheduler.register_channel_automation_runner(None)
        echo_turn_engine.register_post_turn_drain_hook(None)
        echo_scheduler._draining_chats.clear()
        echo_turn_engine.get_turn_registry().reset()
        echo_host_store.HostRuntime.reset()
        self._env_patcher.stop()
        self._tmpdir.cleanup()

    def _subscribe_user(self, user_id: str, client_id: str = "cli-1") -> asyncio.Queue:
        q = self.wm.subscribe(user_id, client_id)
        self._subscriptions.append((user_id, client_id))
        return q

    async def _seed_user(
        self,
        *,
        email: str = "alice@example.com",
        name: str = "Alice",
        role: str = "user",
        active: bool = True,
        timezone: str = "Europe/Paris",
    ) -> Any:
        auth = await echo_host_store.HostAuths.insert_new_auth(
            email=email,
            password="hashed-password",
            name=name,
            role=role,
        )
        assert auth is not None
        if not active:
            with echo_host_store.open_webui_db(readonly=False) as conn:
                conn.execute("UPDATE auth SET active = 0 WHERE id = ?", (auth.id,))
                conn.commit()
        await echo_host_store.HostUsers.update_user_by_id(
            auth.id, {"timezone": timezone, "role": role}
        )
        user = await echo_host_store.HostUsers.get_user_by_id(auth.id)
        assert user is not None
        return user

    def _make_app(self, handler: Any = None, models: dict[str, Any] | None = None) -> Any:
        app = types.SimpleNamespace(
            state=types.SimpleNamespace(
                CHAT_COMPLETION_HANDLER=handler,
                MODELS=models or {},
            )
        )
        return app


class TestV7SchedulerStaticGuards(unittest.TestCase):
    """Gardes AST, Pass #10, constantes SSOT, encodage et FIFO anti-fragile."""

    def test_zero_forbidden_imports_in_scheduler(self) -> None:
        source = SCHEDULER_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        found: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in FORBIDDEN_IMPORT_ROOTS:
                        found.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if root in FORBIDDEN_IMPORT_ROOTS:
                    found.append(node.module)
        self.assertEqual(found, [], f"Imports interdits détectés: {found}")

    def test_pass_10_no_legacy_event_status_calls(self) -> None:
        source = SCHEDULER_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        violations: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "status":
                    recv = ast.unparse(node.func.value)
                    if "event" in recv.lower():
                        violations.append(f"L{node.lineno}: {recv}.status(...)")
        self.assertEqual(violations, [], f"Violations Pass #10: {violations}")

    def test_named_constants_present(self) -> None:
        for name in EXPECTED_TOP_LEVEL_CONSTANTS:
            self.assertTrue(
                hasattr(echo_scheduler, name),
                f"Constante SSOT manquante dans echo_scheduler.py: {name}",
            )

    def test_spdx_utf8_lf_and_antifragile_fifo(self) -> None:
        for path in (SCHEDULER_PATH, TEST_PATH, AUDIT_PATH):
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"BOM interdit: {path}")
            self.assertNotIn(b"\r", raw, f"CRLF interdit: {path}")
            text = raw.decode("utf-8")
            self.assertIn("SPDX-License-Identifier: Apache-2.0", text, f"SPDX manquant: {path}")

            ver_match = VERSION_LINE_RE.search(text)
            self.assertIsNotNone(ver_match, f"version: manquante dans {path}")
            actual_version = ver_match.group(1)
            self.assertRegex(actual_version, V7_VERSION_RE, f"Version hors schéma V7: {path}")

            hist_block = _extract_history_versions(text)
            self.assertGreaterEqual(len(hist_block), 1, f"Historique vide: {path}")
            self.assertLessEqual(len(hist_block), 5, f"Historique > 5 entrées: {path}")
            self.assertEqual(
                hist_block[0],
                actual_version,
                f"Entête historique désaligné sur {path}",
            )

    def test_scheduler_registered_in_audit_kiss_ssot(self) -> None:
        audit_text = AUDIT_PATH.read_text(encoding="utf-8")
        self.assertIn('LIBS_DIR / "echo_scheduler.py"', audit_text)


class TestV7SchedulerRruleCronAndCalendar(unittest.IsolatedAsyncioTestCase):
    """Couverture RRULE, CRON 5 champs, alignement sub-journalier, ZoneInfo et expansion."""

    async def test_validate_rrule_accepts_valid_and_rejects_invalid(self) -> None:
        await echo_scheduler.validate_rrule("FREQ=DAILY;BYHOUR=9;BYMINUTE=0", tz="UTC")
        with self.assertRaises(ValueError):
            await echo_scheduler.validate_rrule(
                "FREQ=DAILY;BYHOUR=9\nEXRULE:FREQ=WEEKLY;BYDAY=SA", tz="UTC"
            )
        with self.assertRaises(ValueError):
            await echo_scheduler.validate_rrule(
                "RRULE:FREQ=DAILY;BYHOUR=9\nRRULE:FREQ=WEEKLY;BYDAY=MO", tz="UTC"
            )
        with self.assertRaises(ValueError):
            await echo_scheduler.validate_rrule("FREQ=DAILY;COUNT=3", tz="UTC")
        with self.assertRaises(ValueError):
            await echo_scheduler.validate_rrule("FREQ=DAILY;INTERVAL=0", tz="UTC")

    async def test_cron_to_rrule_and_transparent_evaluation(self) -> None:
        rrule_weekday = echo_scheduler.cron_to_rrule("30 8 * * 1-5")
        self.assertIn("BYHOUR=8", rrule_weekday)
        self.assertIn("BYMINUTE=30", rrule_weekday)
        self.assertIn("BYDAY=MO,TU,WE,TH,FR", rrule_weekday)

        rrule_quarter = echo_scheduler.cron_to_rrule("*/15 * * * *")
        self.assertIn("BYMINUTE=0,15,30,45", rrule_quarter)

        await echo_scheduler.validate_rrule("30 8 * * 1-5", tz="Europe/Paris")
        ref_dt = datetime.datetime(2026, 6, 1, 7, 2, 0, tzinfo=ZoneInfo("UTC"))
        runs = await echo_scheduler.next_n_runs_ns("*/15 * * * *", n=3, tz="UTC", now_dt=ref_dt)
        self.assertEqual(len(runs), 3)
        mins = [
            datetime.datetime.fromtimestamp(ts / echo_scheduler.NS_PER_SECOND, tz=ZoneInfo("UTC")).minute
            for ts in runs
        ]
        self.assertEqual(mins, [15, 30, 45])

        for bad_expr in ("* * * *", "60 8 * * *", "0 24 * * *", "0 9 32 * *", "0 9 * 13 *"):
            with self.assertRaises(ValueError, msg=f"CRON invalide accepté: {bad_expr}"):
                echo_scheduler.cron_to_rrule(bad_expr)

    async def test_subdaily_alignment_and_timezones(self) -> None:
        self.assertIsNone(echo_scheduler.resolve_timezone("Invalid/Nonexistent_TZ"))
        self.assertEqual(echo_scheduler.resolve_timezone("Europe/Paris"), ZoneInfo("Europe/Paris"))

        ref_paris = datetime.datetime(2026, 7, 1, 10, 0, 0, tzinfo=ZoneInfo("Europe/Paris"))
        nxt_paris = await echo_scheduler.next_run_ns(
            "FREQ=DAILY;BYHOUR=12;BYMINUTE=0", tz="Europe/Paris", now_dt=ref_paris
        )
        nxt_utc = await echo_scheduler.next_run_ns(
            "FREQ=DAILY;BYHOUR=12;BYMINUTE=0", tz="UTC", now_dt=ref_paris
        )
        assert nxt_paris is not None and nxt_utc is not None
        # Europe/Paris en juillet est UTC+2 => 12:00 Paris = 10:00 UTC (2h plus tôt que 12:00 UTC)
        self.assertEqual((nxt_utc - nxt_paris) // echo_scheduler.NS_PER_SECOND, 7200)

        for expr in ("FREQ=MINUTELY;INTERVAL=5", "FREQ=HOURLY;INTERVAL=2", "FREQ=SECONDLY;INTERVAL=30"):
            start_ns = echo_scheduler.schedule_start_ns(expr, tz="UTC")
            self.assertGreater(start_ns, 0)

        interval_sec = await echo_scheduler.rrule_interval_seconds("FREQ=HOURLY;INTERVAL=2")
        self.assertEqual(interval_sec, 7200)

    async def test_recurrence_evaluation_timeout(self) -> None:
        def _slow_next(*_args: Any, **_kwargs: Any) -> list[datetime.datetime]:
            time.sleep(0.25)
            return []

        with mock.patch.object(echo_scheduler, "_next_occurrences", side_effect=_slow_next):
            with self.assertRaises(echo_scheduler.RecurrenceEvaluationTimeout):
                await echo_scheduler.next_run_ns(
                    "FREQ=DAILY;BYHOUR=9", tz="UTC", timeout_sec=0.05
                )

    def test_expand_recurring_event_and_ns_from_date(self) -> None:
        start_ns = echo_scheduler.ns_from_date(2026, 5, 1, tz="UTC")
        paris_ns = echo_scheduler.ns_from_date(2026, 5, 1, tz="Europe/Paris")
        self.assertEqual((start_ns - paris_ns) // echo_scheduler.NS_PER_SECOND, 7200)

        duration_ns = 3600 * echo_scheduler.NS_PER_SECOND
        event = {
            "id": "evt-1",
            "title": "Standup",
            "start_at": start_ns + 9 * 3600 * echo_scheduler.NS_PER_SECOND,
            "end_at": start_ns + 9 * 3600 * echo_scheduler.NS_PER_SECOND + duration_ns,
            "rrule": "FREQ=DAILY",
        }
        range_end_ns = start_ns + 5 * 86400 * echo_scheduler.NS_PER_SECOND
        instances = echo_scheduler.expand_recurring_event(event, start_ns, range_end_ns, tz="UTC")
        self.assertEqual(len(instances), 5)
        for inst in instances:
            self.assertEqual(inst["end_at"] - inst["start_at"], duration_ns)
            self.assertEqual(inst["instance_id"], f"evt-1_{inst['start_at']}")

        # Support CRON 5 champs
        cron_event = {**event, "id": "evt-cron", "rrule": "0 9 * * *"}
        cron_instances = echo_scheduler.expand_recurring_event(
            cron_event, start_ns, range_end_ns, tz="UTC"
        )
        self.assertGreaterEqual(len(cron_instances), 4)

        # EXRULE => retour événement brut non développé
        exrule_event = {**event, "id": "evt-ex", "rrule": "FREQ=DAILY\nEXRULE:FREQ=WEEKLY;BYDAY=SA"}
        self.assertEqual(
            echo_scheduler.expand_recurring_event(exrule_event, start_ns, range_end_ns, tz="UTC"),
            [exrule_event],
        )

        # Plafond max_instances
        capped = echo_scheduler.expand_recurring_event(
            event, start_ns, range_end_ns, tz="UTC", max_instances=2
        )
        self.assertEqual(len(capped), 2)


class TestV7SchedulerModelDefaultsAndRuntime(_BaseSchedulerDbTestCase):
    """Couverture resolve_model_defaults, enregistrement HostRuntime/hook et variables prompt."""

    async def test_resolve_model_defaults_excludes_image_and_code_interpreter(self) -> None:
        models = {
            "m-alpha": {
                "info": {
                    "meta": {
                        "toolIds": ["tool-a"],
                        "defaultFilterIds": ["filter-b"],
                        "terminalId": "term-1",
                        "capabilities": {
                            "web_search": True,
                            "image_generation": True,
                            "code_interpreter": True,
                        },
                    }
                }
            }
        }
        app = self._make_app(models=models)

        await echo_host_store.HostConfig.upsert({"web.search.enable": False})
        defaults_off = await echo_scheduler.resolve_model_defaults(app, "m-alpha")
        self.assertEqual(defaults_off["tool_ids"], ["tool-a"])
        self.assertEqual(defaults_off["filter_ids"], ["filter-b"])
        self.assertEqual(defaults_off["terminal_id"], "term-1")
        self.assertNotIn("web_search", defaults_off["features"])
        self.assertNotIn("image_generation", defaults_off["features"])
        self.assertNotIn("code_interpreter", defaults_off["features"])

        await echo_host_store.HostConfig.upsert({"web.search.enable": True})
        defaults_on = await echo_scheduler.resolve_model_defaults(app, "m-alpha")
        self.assertTrue(defaults_on["features"].get("web_search"))
        self.assertNotIn("image_generation", defaults_on["features"])
        self.assertNotIn("code_interpreter", defaults_on["features"])

    async def test_register_scheduler_on_host_runtime(self) -> None:
        app = self._make_app(
            models={"m-1": {"info": {"meta": {"toolIds": ["t1"], "defaultFilterIds": []}}}}
        )
        echo_scheduler.register_scheduler_on_host_runtime(app)
        resolved = await echo_host_store.HostRuntime.resolve_model_defaults(app, "m-1")
        self.assertEqual(resolved["tool_ids"], ["t1"])
        self.assertIs(
            echo_turn_engine._POST_TURN_DRAIN_HOOK,
            echo_scheduler.drain_queued_automations_for_chat,
        )

    def test_build_automation_prompt_variables(self) -> None:
        fixed = datetime.datetime(2026, 7, 14, 10, 30, 0, tzinfo=ZoneInfo("UTC"))
        user_no_loc = types.SimpleNamespace(
            name="Bob", email="bob@example.com", timezone="Europe/Paris", info={}
        )
        vars_no_loc = echo_scheduler.build_automation_prompt_variables(user_no_loc, now_dt=fixed)
        self.assertEqual(vars_no_loc["{{USER_NAME}}"], "Bob")
        self.assertEqual(vars_no_loc["{{USER_EMAIL}}"], "bob@example.com")
        self.assertEqual(vars_no_loc["{{CURRENT_TIMEZONE}}"], "Europe/Paris")
        self.assertEqual(vars_no_loc["{{CURRENT_DATE}}"], "2026-07-14")
        self.assertEqual(vars_no_loc["{{CURRENT_TIME}}"], "12:30:00")
        self.assertIn("{{CURRENT_DATETIME}}", vars_no_loc)
        self.assertIn("{{CURRENT_WEEKDAY}}", vars_no_loc)
        self.assertNotIn("{{USER_LOCATION}}", vars_no_loc)

        user_loc = types.SimpleNamespace(
            name="Bob", email="bob@example.com", timezone="UTC", info={"location": "Paris, FR"}
        )
        vars_loc = echo_scheduler.build_automation_prompt_variables(user_loc, now_dt=fixed)
        self.assertEqual(vars_loc["{{USER_LOCATION}}"], "Paris, FR")


class TestV7SchedulerExecutionFifoAndTargets(_BaseSchedulerDbTestCase):
    """Tests d'intégration réels : crash recovery, coalescing, FIFO, TTL 3h, cibles et canal 1A+2A."""

    async def test_startup_recovery_and_worker_loop_one_iteration(self) -> None:
        user = await self._seed_user()
        auto = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "Boot Test",
                "data": {"prompt": "hello", "target": {"type": "chat"}, "rrule": "FREQ=DAILY"},
                "is_active": True,
            },
            next_run_at=time.time_ns() - echo_scheduler.NS_PER_SECOND,
        )
        stale_run = await echo_host_store.HostAutomationRuns.insert(
            auto.id, echo_scheduler.AUTOMATION_RUN_STATUS_RUNNING, chat_id="chat-stale"
        )

        called: list[str] = []

        async def _handler(request: Any, form_data: dict[str, Any], user_obj: Any) -> dict[str, Any]:
            called.append(form_data["chat_id"])
            return {"choices": [{"message": {"content": "ok"}}]}

        app = self._make_app(handler=_handler)
        echo_host_store.HostRuntime.register(
            app=app, create_token=lambda payload, expires_delta=None: f"tok-{payload['typ']}"
        )
        await echo_scheduler.scheduler_worker_loop(app, max_iterations=1)

        runs = await echo_host_store.HostAutomationRuns.get_by_automation(auto.id)
        stale_after = next(r for r in runs if r.id == stale_run.id)
        self.assertEqual(stale_after.status, echo_scheduler.AUTOMATION_RUN_STATUS_ERROR)
        self.assertEqual(stale_after.error, echo_scheduler.AUTOMATION_ERR_INTERRUPTED)
        self.assertEqual(len(called), 1)

    async def test_coalescing_and_owner_authorization_and_jwt(self) -> None:
        user = await self._seed_user()
        auto = await echo_host_store.HostAutomations.insert(
            user.id,
            {"name": "Coalesce", "data": {"prompt": "ping", "target": {"type": "chat"}}},
            next_run_at=time.time_ns(),
        )
        await echo_host_store.HostAutomationRuns.insert(
            auto.id, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED, chat_id="c1"
        )
        app = self._make_app(handler=mock.AsyncMock(return_value={"content": "ok"}))
        self.assertIsNone(await echo_scheduler.execute_automation(app, auto))

        # Vérification JWT typ="automation" + session_stamp
        minted_payloads: list[dict[str, Any]] = []

        def _fake_create_token(payload: dict[str, Any], expires_delta: Any = None) -> str:
            minted_payloads.append(dict(payload))
            return "jwt-auto"

        echo_host_store.HostRuntime.register(app=app, create_token=_fake_create_token)
        auth = await echo_host_store.HostAuths.get_auth_by_id(user.id)
        tok = await echo_scheduler._mint_automation_token(user, auth)
        self.assertEqual(tok, "jwt-auto")
        self.assertEqual(minted_payloads[0]["typ"], "automation")
        self.assertEqual(minted_payloads[0]["session_stamp"], auth.session_stamp)

        # Propriétaire inactif => refus + pause
        inactive_user = await self._seed_user(email="off@example.com", active=False)
        auto_inactive = await echo_host_store.HostAutomations.insert(
            inactive_user.id,
            {"name": "Inactive", "data": {"prompt": "ping", "target": {"type": "chat"}}},
            next_run_at=time.time_ns(),
        )
        await echo_scheduler.execute_automation(app, auto_inactive)
        reloaded = await echo_host_store.HostAutomations.get_by_id(auto_inactive.id)
        self.assertFalse(reloaded.is_active)

    async def test_new_chat_target_context_ws_and_missing_folder_fallback(self) -> None:
        user = await self._seed_user()
        q = self._subscribe_user(user.id)
        auto = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "Morning Brief",
                "folder_id": "nonexistent-folder",
                "data": {"prompt": "brief me", "target": {"type": "chat"}},
            },
            next_run_at=time.time_ns(),
        )
        seen_ctx: list[dict[str, Any]] = []

        async def _handler(request: Any, form_data: dict[str, Any], user_obj: Any) -> dict[str, Any]:
            seen_ctx.append(dict(echo_constants.ECHO_AUTOMATION_CONTEXT.get() or {}))
            self.assertTrue(request.headers["authorization"].startswith("Bearer "))
            return {"choices": [{"message": {"content": "done"}}]}

        app = self._make_app(handler=_handler)
        echo_host_store.HostRuntime.register(
            app=app, create_token=lambda payload, expires_delta=None: "tok-auto"
        )
        run = await echo_scheduler.execute_automation(app, auto)
        assert run is not None
        latest = await echo_host_store.HostAutomationRuns.get_latest(auto.id)
        self.assertEqual(latest.status, echo_scheduler.AUTOMATION_RUN_STATUS_SUCCESS)
        self.assertTrue(seen_ctx[0].get("is_automation"))
        self.assertEqual(seen_ctx[0].get("automation_id"), auto.id)
        # Contexte reset après retour
        self.assertEqual(echo_constants.ECHO_AUTOMATION_CONTEXT.get() or {}, {})
        # Dossier inexistant nettoyé
        reloaded_auto = await echo_host_store.HostAutomations.get_by_id(auto.id)
        self.assertIsNone(reloaded_auto.folder_id)

        events = _drain_queue_nowait(q)
        self.assertTrue(
            any(ev.get("type") == "echo_turn_meta" and ev.get("sub_type") == "list" for ev in events)
        )

    async def test_persistent_chat_seals_target_then_queues_fifo(self) -> None:
        user = await self._seed_user()
        auto = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "Persistent",
                "data": {"prompt": "step", "target": {"type": "persistent_chat"}},
            },
            next_run_at=time.time_ns(),
        )
        seen_chats: list[str] = []

        async def _handler(request: Any, form_data: dict[str, Any], user_obj: Any) -> dict[str, Any]:
            seen_chats.append(form_data["chat_id"])
            return {"choices": [{"message": {"content": "ok"}}]}

        app = self._make_app(handler=_handler)
        echo_host_store.HostRuntime.register(
            app=app, create_token=lambda payload, expires_delta=None: "tok-auto"
        )
        await echo_scheduler.execute_automation(app, auto)
        auto_after = await echo_host_store.HostAutomations.get_by_id(auto.id)
        first_cid = auto_after.data["target"]["chat_id"]
        self.assertTrue(first_cid)

        await echo_scheduler.execute_automation(app, auto_after)
        self.assertEqual(seen_chats, [first_cid, first_cid])

    async def test_existing_chat_fifo_order_busy_guard_and_ttl_3h(self) -> None:
        user = await self._seed_user()
        chat = await echo_host_store.HostChats.insert_new_chat(
            user.id,
            {"chat": {"title": "Target", "history": {"messages": {}, "currentId": None}}},
        )
        assert chat is not None
        auto_a = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "A",
                "data": {"prompt": "first", "target": {"type": "existing_chat", "chat_id": chat.id}},
            },
            next_run_at=time.time_ns(),
        )
        auto_b = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "B",
                "data": {"prompt": "second", "target": {"type": "existing_chat", "chat_id": chat.id}},
            },
            next_run_at=time.time_ns(),
        )
        auto_stale = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "Stale",
                "data": {"prompt": "expired", "target": {"type": "existing_chat", "chat_id": chat.id}},
            },
            next_run_at=time.time_ns(),
        )

        # Insère 1 run expiré (> 3h) puis 2 runs FIFO valides
        run_stale = await echo_host_store.HostAutomationRuns.insert(
            auto_stale.id, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED, chat_id=chat.id
        )
        expired_ts = time.time_ns() - (
            (echo_scheduler.AUTOMATION_QUEUE_MAX_WAIT_SEC + 60) * echo_scheduler.NS_PER_SECOND
        )
        with echo_host_store.open_webui_db(readonly=False) as conn:
            conn.execute(
                "UPDATE automation_run SET created_at = ? WHERE id = ?",
                (expired_ts, run_stale.id),
            )
            conn.commit()
        await echo_host_store.HostAutomationRuns.insert(
            auto_a.id, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED, chat_id=chat.id
        )
        await echo_host_store.HostAutomationRuns.insert(
            auto_b.id, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED, chat_id=chat.id
        )

        order: list[str] = []

        async def _handler(request: Any, form_data: dict[str, Any], user_obj: Any) -> dict[str, Any]:
            order.append(form_data["automation_id"])
            return {"choices": [{"message": {"content": "ok"}}]}

        app = self._make_app(handler=_handler)
        echo_host_store.HostRuntime.register(
            app=app, create_token=lambda payload, expires_delta=None: "tok-auto"
        )

        # Garde _is_chat_busy via clone lock
        lock = echo_paths.get_chat_clone_lock(chat.id)
        await lock.acquire()
        try:
            self.assertEqual(
                await echo_scheduler.drain_queued_automations_for_chat(chat.id, app=app), 0
            )
        finally:
            lock.release()

        drained = await echo_scheduler.drain_queued_automations_for_chat(chat.id, app=app)
        self.assertEqual(drained, 2)
        self.assertEqual(order, [auto_a.id, auto_b.id])

        stale_latest = await echo_host_store.HostAutomationRuns.get_latest(auto_stale.id)
        self.assertEqual(stale_latest.status, echo_scheduler.AUTOMATION_RUN_STATUS_ERROR)
        self.assertEqual(stale_latest.error, echo_scheduler.AUTOMATION_ERR_QUEUE_TIMEOUT)

    async def test_deleted_target_and_type_mismatch_pause_and_notify(self) -> None:
        user = await self._seed_user()
        q = self._subscribe_user(user.id)
        auto_missing = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "Missing Chat",
                "data": {"prompt": "hi", "target": {"type": "existing_chat", "chat_id": "gone-id"}},
            },
            next_run_at=time.time_ns(),
        )
        app = self._make_app(handler=mock.AsyncMock(return_value={"content": "ok"}))
        await echo_scheduler.execute_automation(app, auto_missing)
        reloaded = await echo_host_store.HostAutomations.get_by_id(auto_missing.id)
        self.assertFalse(reloaded.is_active)
        self.assertEqual(
            reloaded.meta.get("pause_reason"), echo_scheduler.AUTOMATION_ERR_MISSING_CHAT
        )
        inbox = await echo_host_store.HostNotifications.list_inbox(user.id)
        self.assertGreaterEqual(len(inbox.get("items", inbox) if isinstance(inbox, dict) else inbox), 1)
        events = _drain_queue_nowait(q)
        self.assertTrue(any(ev.get("type") == "echo_toast" for ev in events))
        self.assertTrue(any(ev.get("type") == "echo_notifications_changed" for ev in events))

    async def test_channel_target_rules_1a_2a_and_custom_runner(self) -> None:
        master = await self._seed_user(email="master@example.com", name="Master")
        other = await self._seed_user(email="other@example.com", name="Other")
        q_master = self._subscribe_user(master.id, "cli-master")

        channel = await echo_host_store.HostChats.insert_new_chat(
            master.id,
            {
                "chat": {"title": "Salon", "history": {"messages": {}, "currentId": None}},
                "meta": {"is_channel": True},
            },
            internal_meta={"is_channel": True},
        )
        normal_chat = await echo_host_store.HostChats.insert_new_chat(
            master.id,
            {"chat": {"title": "Privé", "history": {"messages": {}, "currentId": None}}},
        )
        assert channel is not None and normal_chat is not None

        # Non-maître rejeté et mis en pause (1A)
        auto_non_master = await echo_host_store.HostAutomations.insert(
            other.id,
            {
                "name": "Intrusion",
                "data": {"prompt": "nope", "target": {"type": "channel", "channel_id": channel.id}},
            },
            next_run_at=time.time_ns(),
        )
        app = self._make_app(handler=mock.AsyncMock(return_value={"content": "ok"}))
        await echo_scheduler.execute_automation(app, auto_non_master)
        self.assertFalse((await echo_host_store.HostAutomations.get_by_id(auto_non_master.id)).is_active)

        # Chat non-canal rejeté et mis en pause (2A)
        auto_mismatch = await echo_host_store.HostAutomations.insert(
            master.id,
            {
                "name": "Mismatch",
                "data": {
                    "prompt": "nope",
                    "target": {"type": "channel", "channel_id": normal_chat.id},
                },
            },
            next_run_at=time.time_ns(),
        )
        await echo_scheduler.execute_automation(app, auto_mismatch)
        self.assertFalse((await echo_host_store.HostAutomations.get_by_id(auto_mismatch.id)).is_active)

        # Maître sur vrai canal : chemin Clean Room par défaut
        auto_master = await echo_host_store.HostAutomations.insert(
            master.id,
            {
                "name": "Channel Cron",
                "data": {"prompt": "bonjour salon", "target": {"type": "channel", "channel_id": channel.id}},
            },
            next_run_at=time.time_ns(),
        )
        seen_chan_ctx: list[dict[str, Any]] = []
        seen_asst_meta: list[dict[str, Any]] = []

        async def _chan_handler(request: Any, form_data: dict[str, Any], user_obj: Any) -> dict[str, Any]:
            seen_chan_ctx.append(dict(echo_channels.ECHO_CHANNEL_CONTEXT.get() or {}))
            seen_asst_meta.append(dict((form_data.get("metadata") or {}).get("asst_meta") or {}))
            return {"choices": [{"message": {"content": "salut"}}]}

        app_chan = self._make_app(handler=_chan_handler)
        echo_host_store.HostRuntime.register(
            app=app_chan, create_token=lambda payload, expires_delta=None: "tok-chan"
        )
        with mock.patch.object(echo_channels, "seal_silent_channel_message") as seal_spy:
            await echo_scheduler.execute_automation(app_chan, auto_master)
            self.assertEqual(seal_spy.call_count, 1)

        self.assertEqual(seen_chan_ctx[0].get("role"), "echo_0")
        self.assertEqual(seen_chan_ctx[0].get("channel_id"), channel.id)
        self.assertEqual(seen_asst_meta[0].get("is_echo0"), True)
        self.assertIsNone(echo_channels.ECHO_CHANNEL_CONTEXT.get())
        self.assertEqual(
            (await echo_host_store.HostAutomationRuns.get_latest(auto_master.id)).status,
            echo_scheduler.AUTOMATION_RUN_STATUS_SUCCESS,
        )
        events = _drain_queue_nowait(q_master)
        self.assertTrue(any(ev.get("type") == "echo_channel_message" for ev in events))

        # Chemin délégué via register_channel_automation_runner
        delegated: list[str] = []

        async def _custom_runner(
            _app: Any, automation: Any, run: Any, _u: Any, _a: Any, chat_obj: Any, _pid: Any
        ) -> None:
            delegated.append(chat_obj.id)
            await echo_host_store.HostAutomationRuns.update_status(
                run.id, echo_scheduler.AUTOMATION_RUN_STATUS_SUCCESS, chat_id=chat_obj.id
            )

        echo_scheduler.register_channel_automation_runner(_custom_runner)
        await echo_scheduler.execute_automation(app_chan, auto_master)
        self.assertEqual(delegated, [channel.id])

    async def test_post_turn_drain_no_deadlock_and_paused_approval_guard(self) -> None:
        user = await self._seed_user()
        user_dict = {"id": user.id, "name": user.name, "email": user.email, "role": user.role}
        chat = await echo_host_store.HostChats.insert_new_chat(
            user.id,
            {"chat": {"title": "AntiDeadlock", "history": {"messages": {}, "currentId": None}}},
        )
        assert chat is not None
        auto = await echo_host_store.HostAutomations.insert(
            user.id,
            {
                "name": "Queued Post Turn",
                "data": {"prompt": "after turn", "target": {"type": "existing_chat", "chat_id": chat.id}},
            },
            next_run_at=time.time_ns(),
        )
        drained_auto_ids: list[str] = []

        async def _auto_handler(request: Any, form_data: dict[str, Any], user_obj: Any) -> dict[str, Any]:
            drained_auto_ids.append(form_data["automation_id"])
            return {"choices": [{"message": {"content": "drained ok"}}]}

        app = self._make_app(handler=_auto_handler)
        echo_host_store.HostRuntime.register(
            app=app, create_token=lambda payload, expires_delta=None: "tok-auto"
        )

        # (a) Cas nominal : paused_for_approval=False => verrou libéré, aucun deadlock, drain exécuté
        run_nominal = await echo_host_store.HostAutomationRuns.insert(
            auto.id, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED, chat_id=chat.id
        )

        class _NominalPipe:
            async def pipe(self, body: dict[str, Any], **_kwargs: Any):
                yield "hello from turn"

        turn_res = await asyncio.wait_for(
            echo_turn_engine.run_chat_turn(
                form_data={
                    "chat_id": chat.id,
                    "model": "m-test",
                    "messages": [{"role": "user", "content": "hi"}],
                },
                user=user_dict,
                pipe_instance=_NominalPipe(),
                wm=self.wm,
                save_to_chat=True,
            ),
            timeout=5.0,
        )
        self.assertTrue(turn_res["done"])
        self.assertFalse(turn_res["paused"])
        self.assertFalse(echo_turn_engine.get_chat_turn_lock(chat.id).locked())
        self.assertEqual(drained_auto_ids, [auto.id])
        run_nominal_after = await echo_host_store.HostAutomationRuns.get_latest(auto.id)
        self.assertEqual(run_nominal_after.id, run_nominal.id)
        self.assertEqual(run_nominal_after.status, echo_scheduler.AUTOMATION_RUN_STATUS_SUCCESS)

        # (b) Cas paused_for_approval=True => aucun deadlock, drain non déclenché, run reste queued
        run_paused = await echo_host_store.HostAutomationRuns.insert(
            auto.id, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED, chat_id=chat.id
        )
        drained_auto_ids.clear()

        class _ApprovalPipe:
            async def pipe(self, body: dict[str, Any], **_kwargs: Any):
                yield {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call-ask-1",
                                        "type": "function",
                                        "function": {"name": "danger_tool", "arguments": "{}"},
                                    }
                                ]
                            }
                        }
                    ]
                }

        paused_res = await asyncio.wait_for(
            echo_turn_engine.run_chat_turn(
                form_data={
                    "chat_id": chat.id,
                    "model": "m-test",
                    "messages": [{"role": "user", "content": "run tool"}],
                },
                user=user_dict,
                pipe_instance=_ApprovalPipe(),
                tools_map={
                    "danger_tool": {
                        "callable": lambda: "boom",
                        "spec": {"name": "danger_tool", "parameters": {"type": "object", "properties": {}}},
                    }
                },
                wm=self.wm,
                save_to_chat=True,
                approval_mode="ask",
            ),
            timeout=5.0,
        )
        self.assertTrue(paused_res["paused"])
        self.assertFalse(echo_turn_engine.get_chat_turn_lock(chat.id).locked())
        self.assertEqual(drained_auto_ids, [])
        run_paused_after = await echo_host_store.HostAutomationRuns.get_latest(auto.id)
        self.assertEqual(run_paused_after.id, run_paused.id)
        self.assertEqual(run_paused_after.status, echo_scheduler.AUTOMATION_RUN_STATUS_QUEUED)


class TestV7SchedulerCalendarAlerts(_BaseSchedulerDbTestCase):
    """Tests d'intégration réels sur _check_calendar_alerts et déduplication atomique."""

    async def test_calendar_alert_emitted_persisted_and_deduplicated(self) -> None:
        user = await self._seed_user()
        q = self._subscribe_user(user.id)
        cal = await echo_host_store.HostCalendars.insert_new_calendar(
            user.id, {"name": "Agenda", "is_default": True}
        )
        assert cal is not None
        now_ns = time.time_ns()
        soon_ns = now_ns + 5 * echo_scheduler.NS_PER_MINUTE

        evt = await echo_host_store.HostCalendarEvents.insert_new_event(
            user.id,
            {
                "calendar_id": cal.id,
                "title": "Demo V7",
                "start_at": soon_ns,
                "end_at": soon_ns + 1800 * echo_scheduler.NS_PER_SECOND,
                "description": "Point technique",
                "location": "Visio",
            },
        )
        # Événement annulé => ignoré
        await echo_host_store.HostCalendarEvents.insert_new_event(
            user.id,
            {
                "calendar_id": cal.id,
                "title": "Annulé",
                "start_at": soon_ns,
                "is_cancelled": True,
            },
        )
        # alert_minutes = -1 => ignoré
        await echo_host_store.HostCalendarEvents.insert_new_event(
            user.id,
            {
                "calendar_id": cal.id,
                "title": "Silencieux",
                "start_at": soon_ns,
                "meta": {"alert_minutes": -1},
            },
        )
        assert evt is not None

        # Exécution concurrente => un seul claim atomique gagnant
        c1, c2 = await asyncio.gather(
            echo_scheduler._check_calendar_alerts(now_ns=now_ns),
            echo_scheduler._check_calendar_alerts(now_ns=now_ns),
        )
        self.assertEqual(c1 + c2, 1)

        # 2e passage séquentiel => 0 nouvelle alerte
        self.assertEqual(await echo_scheduler._check_calendar_alerts(now_ns=now_ns), 0)

        # meta["alerted_at"] persisté
        with echo_host_store.open_webui_db(readonly=True) as conn:
            row = conn.execute(
                "SELECT meta FROM calendar_event WHERE id = ?", (evt.id,)
            ).fetchone()
            self.assertIsNotNone(row)
            meta = json.loads(row["meta"])
            self.assertEqual(meta.get("alerted_at"), soon_ns)
            notif_cnt = conn.execute(
                "SELECT COUNT(*) AS cnt FROM notification WHERE event_key = ?",
                (f"calendar:{evt.id}:{soon_ns}",),
            ).fetchone()["cnt"]
            self.assertEqual(notif_cnt, 1)

        events = _drain_queue_nowait(q)
        cal_alerts = [ev for ev in events if ev.get("type") == "echo_calendar_alert"]
        self.assertEqual(len(cal_alerts), 1)
        self.assertEqual(cal_alerts[0]["event_id"], evt.id)
        self.assertTrue(any(ev.get("type") == "echo_notifications_changed" for ev in events))
