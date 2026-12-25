# -*- coding: utf-8 -*-
"""Tests unitaires pour les commandes ECHO sérialisées </CMD:id|label> et leur intégration filtres."""

import base64
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
CONFIG_DIR = REPO_ROOT / "01-config"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
COMPACTION_FILTER_PATH = FILTERS_DIR / "context_compaction_filter.py"
NEW_CONTEXT_FILTER_PATH = FILTERS_DIR / "new_context_filter.py"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from echo_constants import (  # noqa: E402
    COMPACTION_TARGET_CONTEXT_PCT,
    ECHO_MAX_CONTEXT_SIZE,
)
from echo_core import (  # noqa: E402
    clean_serialized_slash_commands,
    extract_serialized_slash_commands,
    has_serialized_compact_command,
)
import echo_i18n  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_filter_module(module_name: str, file_path: Path):
    """Charge un filtre OWUI par chemin avec stubs légers pour dépendances optionnelles."""
    saved_pybase64 = sys.modules.get("pybase64")
    if saved_pybase64 is None:
        try:
            import pybase64  # noqa: F401
        except ImportError:
            stub = types.ModuleType("pybase64")
            stub.b64encode = base64.b64encode
            stub.b64decode = base64.b64decode
            sys.modules["pybase64"] = stub

    try:
        spec = importlib.util.spec_from_file_location(module_name, str(file_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if saved_pybase64 is None and isinstance(sys.modules.get("pybase64"), types.ModuleType):
            if getattr(sys.modules["pybase64"], "__file__", None) is None:
                sys.modules.pop("pybase64", None)


class TestSerializedSlashCommandHelpers(unittest.TestCase):
    """Validation des helpers SSOT dans echo_core.py."""

    def test_extract_single_command(self):
        matched, has_compact = extract_serialized_slash_commands(
            "</CMD:goal|goal>",
            config_dir=str(CONFIG_DIR),
        )
        self.assertEqual([e["id"] for e in matched], ["goal"])
        self.assertFalse(has_compact)

    def test_extract_combined_anywhere_and_deduplicated(self):
        matched, has_compact = extract_serialized_slash_commands(
            "Fais X </CMD:goal|goal> puis </CMD:redacteur|rédacteur> merci",
            config_dir=str(CONFIG_DIR),
        )
        self.assertEqual([e["id"] for e in matched], ["goal", "redacteur"])
        self.assertFalse(has_compact)

        matched_dup, has_compact_dup = extract_serialized_slash_commands(
            "</CMD:goal|goal> a </CMD:redacteur|rédacteur> b </CMD:goal|goal>",
            config_dir=str(CONFIG_DIR),
        )
        self.assertEqual([e["id"] for e in matched_dup], ["goal", "redacteur"])
        self.assertFalse(has_compact_dup)

    def test_extract_accented_canonical_ids(self):
        matched, has_compact = extract_serialized_slash_commands(
            "</CMD:resume|résumé> et </CMD:redacteur|rédacteur>",
            config_dir=str(CONFIG_DIR),
        )
        self.assertEqual([e["id"] for e in matched], ["resume", "redacteur"])
        self.assertEqual([e["slash"] for e in matched], ["/résumé", "/rédacteur"])
        self.assertFalse(has_compact)

    def test_extract_compact_flag_only(self):
        for tag in ("</CMD:compact|compact>", "</CMD:compacter|compacter>"):
            with self.subTest(tag=tag):
                matched, has_compact = extract_serialized_slash_commands(
                    f"Avant {tag} après",
                    config_dir=str(CONFIG_DIR),
                )
                self.assertEqual(matched, [])
                self.assertTrue(has_compact)

    def test_extract_unknown_and_reject_raw_or_html(self):
        matched_unk, has_compact_unk = extract_serialized_slash_commands(
            "</CMD:inconnue|inconnue>",
            config_dir=str(CONFIG_DIR),
        )
        self.assertEqual(matched_unk, [])
        self.assertFalse(has_compact_unk)

        for sample in (
            "/goal Fais X",
            "Fais X /goal maintenant",
            "</div>",
            "</plan>",
            "</status>",
            "<div>ok</div></plan></status>",
        ):
            with self.subTest(sample=sample):
                matched, has_compact = extract_serialized_slash_commands(
                    sample,
                    config_dir=str(CONFIG_DIR),
                )
                self.assertEqual(matched, [])
                self.assertFalse(has_compact)

    def test_clean_renders_slash_and_strips_compact(self):
        self.assertEqual(
            clean_serialized_slash_commands("</CMD:goal|goal> Fais X", config_dir=str(CONFIG_DIR)),
            "/goal Fais X",
        )
        self.assertEqual(
            clean_serialized_slash_commands("</CMD:resume|résumé>", config_dir=str(CONFIG_DIR)),
            "/résumé",
        )
        self.assertEqual(
            clean_serialized_slash_commands(
                "Bonjour </CMD:compact|compact> suite",
                config_dir=str(CONFIG_DIR),
            ),
            "Bonjour suite",
        )
        self.assertEqual(
            clean_serialized_slash_commands(
                "</CMD:compact|compact> suite",
                config_dir=str(CONFIG_DIR),
            ),
            "suite",
        )
        self.assertEqual(
            clean_serialized_slash_commands(
                "suite </CMD:compact|compact>",
                config_dir=str(CONFIG_DIR),
            ),
            "suite",
        )
        self.assertEqual(
            clean_serialized_slash_commands(
                "a\n</CMD:compact|compact>\n    b",
                config_dir=str(CONFIG_DIR),
            ),
            "a\n\n    b",
        )
        self.assertEqual(
            clean_serialized_slash_commands("</div> et </plan>", config_dir=str(CONFIG_DIR)),
            "</div> et </plan>",
        )

    def test_has_serialized_compact_command(self):
        self.assertTrue(
            has_serialized_compact_command([{"role": "user", "content": "Go </CMD:compact|compact>"}])
        )
        self.assertFalse(
            has_serialized_compact_command([{"role": "user", "content": "Go /compact"}])
        )
        self.assertTrue(
            has_serialized_compact_command([
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Regarde </CMD:compacter|compacter>"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    ],
                }
            ])
        )
        self.assertFalse(
            has_serialized_compact_command([
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Sans commande"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    ],
                }
            ])
        )
        # Seul le dernier message user est inspecté
        self.assertFalse(
            has_serialized_compact_command([
                {"role": "user", "content": "</CMD:compact|compact>"},
                {"role": "assistant", "content": "OK"},
                {"role": "user", "content": "Nouvelle question sans tag"},
            ])
        )


class TestContextCompactionFilterManualSerialized(unittest.IsolatedAsyncioTestCase):
    """Tests d'intégration de </CMD:compact|compact> dans context_compaction_filter.py."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_filter_module("echo_test_compaction_filter", COMPACTION_FILTER_PATH)

    async def test_manual_compact_bypasses_disabled_toggle_and_reports_below_threshold(self):
        filt = self.mod.Filter()
        user_valves = SimpleNamespace(ENABLE_AUTO_COMPACTION=False)
        body = {
            "chat_id": "chat-1",
            "messages": [{"role": "user", "content": "Bonjour </CMD:compact|compact>"}],
        }
        emitter = mock.AsyncMock()
        prep_mock = mock.AsyncMock(return_value={"eligible": False, "current_tokens": 100000})

        with (
            mock.patch.object(
                self.mod.EchoCompactionEngine,
                "prepare_compaction_context",
                prep_mock,
            ),
            mock.patch.object(self.mod.echo_i18n, "resolve_backend_lang", return_value="fr"),
        ):
            res = await filt.inlet(
                body,
                __user__={"id": "user-1", "valves": user_valves},
                __metadata__={"chat_id": "chat-1", "variables": {}},
                __event_emitter__=emitter,
            )

        self.assertIs(res, body)
        prep_mock.assert_awaited_once()
        kwargs = prep_mock.await_args.kwargs
        self.assertEqual(kwargs["trigger_pct"], COMPACTION_TARGET_CONTEXT_PCT)
        self.assertTrue(kwargs["strict_above"])

        expected_pct = round((100000 / ECHO_MAX_CONTEXT_SIZE) * 100, 1)
        expected_threshold = round(COMPACTION_TARGET_CONTEXT_PCT * 100, 1)
        expected_reason = echo_i18n.t(
            "echo.be.chat_actions.compact_below_threshold",
            "fr",
            pct=expected_pct,
            threshold=expected_threshold,
        )
        expected_status = echo_i18n.t(
            "echo.filter.compaction.postponed",
            "fr",
            reason=expected_reason,
        )

        emitter.assert_awaited_once()
        emitted_event = emitter.await_args.args[0]
        self.assertEqual(emitted_event["type"], "status")
        self.assertTrue(emitted_event["data"]["done"])
        self.assertEqual(emitted_event["data"]["description"], expected_status)

    async def test_raw_slash_compact_does_not_bypass_disabled_toggle(self):
        filt = self.mod.Filter()
        user_valves = SimpleNamespace(ENABLE_AUTO_COMPACTION=False)
        body = {
            "chat_id": "chat-1",
            "messages": [{"role": "user", "content": "/compact"}],
        }
        prep_mock = mock.AsyncMock()

        with mock.patch.object(
            self.mod.EchoCompactionEngine,
            "prepare_compaction_context",
            prep_mock,
        ):
            res = await filt.inlet(
                body,
                __user__={"id": "user-1", "valves": user_valves},
                __metadata__={"chat_id": "chat-1"},
            )

        self.assertIs(res, body)
        prep_mock.assert_not_called()


class TestNewContextFilterSerializedCommands(unittest.IsolatedAsyncioTestCase):
    """Tests d'intégration des commandes sérialisées et du fallback canal dans new_context_filter.py."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_filter_module("echo_test_new_context_filter", NEW_CONTEXT_FILTER_PATH)

    async def _run_inlet(self, user_text: str, chan_ctx=None):
        filt = self.mod.Filter()
        sm = mock.MagicMock()
        sm.get_session_setting.return_value = None
        sm.get_setting.return_value = None
        sm.get_resources.return_value = []
        sm.get_resource.return_value = None

        body = {
            "chat_id": "chat-test-1",
            "metadata": {},
            "messages": [{"id": "u1", "role": "user", "content": user_text}],
        }

        with (
            mock.patch.object(self.mod, "wait_for_chat_clone", mock.AsyncMock(return_value=None)),
            mock.patch.object(self.mod, "EchoStateManager", return_value=sm),
            mock.patch.object(self.mod, "resolve_active_channel_context", return_value=chan_ctx),
            mock.patch.object(self.mod, "load_channel_public_digest_for_partner", return_value=""),
            mock.patch.object(self.mod, "get_echo_version", return_value="6.51.2.1"),
            mock.patch.object(
                self.mod.EchoCompactionEngine,
                "load_active_branch_messages",
                mock.AsyncMock(return_value=[]),
            ),
            mock.patch.object(
                echo_i18n,
                "resolve_user_locale_tz",
                return_value=("fr-FR", "UTC"),
            ),
        ):
            res = await filt.inlet(
                body,
                __user__={"id": "user-1", "name": "Alice"},
                __metadata__={"chat_id": "chat-test-1", "variables": {}},
            )
        return res

    async def test_raw_slash_command_outside_channel_is_not_injected(self):
        res = await self._run_inlet("/goal Fais X", chan_ctx=None)
        draft = res["metadata"]["_echo_user_parts_draft"]
        cmd_parts = [
            p["text"]
            for p in draft
            if isinstance(p, dict) and '<artifact id="AEC_commande"' in p.get("text", "")
        ]
        self.assertEqual(cmd_parts, [])

    async def test_mixed_serialized_commands_and_cleaned_user_request(self):
        res = await self._run_inlet(
            "Fais X </CMD:goal|goal> et </CMD:redacteur|rédacteur> après </CMD:compact|compact>",
            chan_ctx=None,
        )
        draft = res["metadata"]["_echo_user_parts_draft"]
        cmd_parts = [
            p["text"]
            for p in draft
            if isinstance(p, dict) and '<artifact id="AEC_commande"' in p.get("text", "")
        ]
        self.assertEqual(len(cmd_parts), 2)
        self.assertIn('command="/goal"', cmd_parts[0])
        self.assertIn('command="/rédacteur"', cmd_parts[1])

        req_parts = [
            p["text"]
            for p in draft
            if isinstance(p, dict) and "<REQUETE_UTILISATEUR>" in p.get("text", "")
        ]
        self.assertEqual(len(req_parts), 1)
        self.assertIn("Fais X /goal et /rédacteur après", req_parts[0])
        self.assertNotIn("</CMD:", req_parts[0])

    async def test_channel_context_keeps_leading_slash_fallback(self):
        chan_ctx = {
            "channel_id": "chan-1",
            "speaker_name": "Alice",
            "speaker_gender": "F",
            "speaker_role_label": "Membre",
            "is_partner": False,
        }
        res = await self._run_inlet("/goal Fais X", chan_ctx=chan_ctx)
        draft = res["metadata"]["_echo_user_parts_draft"]
        cmd_parts = [
            p["text"]
            for p in draft
            if isinstance(p, dict) and '<artifact id="AEC_commande"' in p.get("text", "")
        ]
        self.assertEqual(len(cmd_parts), 1)
        self.assertIn('command="/goal"', cmd_parts[0])


if __name__ == "__main__":
    unittest.main()
