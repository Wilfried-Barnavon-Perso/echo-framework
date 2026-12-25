# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
Tests unitaires ciblés (isolation stricte de `sys.modules`) :
- Filtrage MPSI du Conseiller Outils (`tool_advisor`) pour les canaux ECHO (Écho #0 & Partenaire Écho #k) et le chat privé.
- Réconciliation des terminaux locaux (`term_`) et SSH (`ssht_`) dans `query_registry`.
"""

import importlib
import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
OWUI_LIBS_DIR = str(REPO_ROOT / "14-owui-libs")
GENERALIST_TOOLS_PATH = REPO_ROOT / "12-owui-tools" / "generalist_tools.py"
QUERY_REGISTRY_TOOL_PATH = REPO_ROOT / "12-owui-tools" / "query_registry_tool.py"

_ISOLATED_GENERALIST_MOD = "_isolated_generalist_tools"
_ISOLATED_QUERY_REGISTRY_MOD = "_isolated_query_registry_tool"
_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _build_open_webui_stubs() -> dict:
    """Construit des stubs minimaux `open_webui.*` destinés à être injectés temporairement via `patch.dict`."""
    pkg_root = types.ModuleType("open_webui")
    pkg_tools = types.ModuleType("open_webui.tools")
    mod_builtin = types.ModuleType("open_webui.tools.builtin")
    for name in (
        "search_calendar_events",
        "create_calendar_event",
        "update_calendar_event",
        "delete_calendar_event",
        "create_automation",
        "update_automation",
        "toggle_automation",
        "delete_automation",
        "TaskItem",
        "create_tasks",
        "update_task",
        "_get_user_tz",
        "_ns_to_dt",
    ):
        setattr(mod_builtin, name, MagicMock(name=name))

    pkg_models = types.ModuleType("open_webui.models")
    mod_folders = types.ModuleType("open_webui.models.folders")
    mod_folders.Folders = MagicMock(name="Folders")
    mod_folders.FolderForm = MagicMock(name="FolderForm")

    mod_tags = types.ModuleType("open_webui.models.tags")
    mod_tags.Tags = MagicMock(name="Tags")

    mod_chats = types.ModuleType("open_webui.models.chats")
    mod_chats.Chats = MagicMock(name="Chats")
    mod_chats.is_internal_chat = MagicMock(name="is_internal_chat", return_value=False)

    mod_automations = types.ModuleType("open_webui.models.automations")
    mod_automations.Automations = MagicMock(name="Automations")

    mod_calendar = types.ModuleType("open_webui.models.calendar")
    mod_calendar.CalendarEvents = MagicMock(name="CalendarEvents")

    pkg_utils = types.ModuleType("open_webui.utils")
    mod_chat_id = types.ModuleType("open_webui.utils.chat_id")
    mod_chat_id.is_saved_chat_id = MagicMock(name="is_saved_chat_id", return_value=True)

    return {
        "open_webui": pkg_root,
        "open_webui.tools": pkg_tools,
        "open_webui.tools.builtin": mod_builtin,
        "open_webui.models": pkg_models,
        "open_webui.models.folders": mod_folders,
        "open_webui.models.tags": mod_tags,
        "open_webui.models.chats": mod_chats,
        "open_webui.models.automations": mod_automations,
        "open_webui.models.calendar": mod_calendar,
        "open_webui.utils": pkg_utils,
        "open_webui.utils.chat_id": mod_chat_id,
    }


def _load_isolated_module(module_name: str, file_path: Path):
    """Charge un module Python depuis son chemin sous un nom privé isolé."""
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Impossible de charger le module isolé : {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _make_tool_spec(name: str, desc: str = "Description test") -> dict:
    return {
        "spec": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": {"arg": {"type": "string"}},
                "required": [],
            },
        }
    }


def _extract_xml_section(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, flags=re.DOTALL)
    return match.group(1) if match else ""


class TestToolAdvisorChannelsAndRegistry(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._added_libs_path = OWUI_LIBS_DIR not in sys.path
        if cls._added_libs_path:
            sys.path.insert(0, OWUI_LIBS_DIR)

        cls._modules_patcher = patch.dict(sys.modules, _build_open_webui_stubs())
        cls._modules_patcher.start()
        try:
            cls.echo_constants = importlib.import_module("echo_constants")
            cls.EchoToolGuidesManager = importlib.import_module("echo_tool_guides").EchoToolGuidesManager
            cls.generalist_tools = _load_isolated_module(_ISOLATED_GENERALIST_MOD, GENERALIST_TOOLS_PATH)
            cls.query_registry_tool = _load_isolated_module(_ISOLATED_QUERY_REGISTRY_MOD, QUERY_REGISTRY_TOOL_PATH)
        except Exception:
            cls._modules_patcher.stop()
            if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
                sys.path.remove(OWUI_LIBS_DIR)
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls._modules_patcher.stop()
        finally:
            sys.modules.pop(_ISOLATED_GENERALIST_MOD, None)
            sys.modules.pop(_ISOLATED_QUERY_REGISTRY_MOD, None)
            if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
                sys.path.remove(OWUI_LIBS_DIR)

    async def test_tool_advisor_channel_echo0_filters_catalog_and_index(self):
        tools_instance = self.generalist_tools.Tools()
        sample_registry = {
            "search_sessions_context": _make_tool_spec("search_sessions_context"),
            "read_codex": _make_tool_spec("read_codex"),
            "manage_terminal": _make_tool_spec("manage_terminal"),
            "update_meta_artifact": _make_tool_spec("update_meta_artifact"),
            "delegate_to_agent": _make_tool_spec("delegate_to_agent"),
            "transfer_codex": _make_tool_spec("transfer_codex"),
            "tool_advisor": _make_tool_spec("tool_advisor"),
        }
        captured = {}

        async def _fake_call_cascade(**kwargs):
            captured["payload"] = kwargs["payload"]
            return (
                {"candidates": [{"content": {"parts": [{"text": "Prescription Écho #0 OK"}]}}]},
                "MODEL_APOLLO",
                None,
            )

        token = self.echo_constants.ECHO_SUBAGENT_CONTEXT.set({})
        try:
            with patch(
                "echo_subagent_hub.get_chat_tools",
                return_value=sample_registry,
            ), patch.object(
                self.generalist_tools,
                "dispatch_tool_cascade",
                new=AsyncMock(side_effect=_fake_call_cascade),
            ), patch.object(
                self.EchoToolGuidesManager,
                "get_hierarchical_index",
                wraps=self.EchoToolGuidesManager.get_hierarchical_index,
            ) as mock_hier_index, patch.object(
                self.EchoToolGuidesManager,
                "resolve_guides",
                wraps=self.EchoToolGuidesManager.resolve_guides,
            ) as mock_resolve_guides:
                result = await tools_instance.tool_advisor(
                    objective="Comment utiliser les réglages interface ECHO-UI et search_sessions_context dans ce canal ?",
                    target_tools="echo_ui_guide",
                    __user__={"id": "u1"},
                    __chat_id__="ch_1",
                    __metadata__={
                        "chat_id": "ch_1",
                        "_echo_channel_ctx": {"role": "echo_0", "channel_id": "ch_1"},
                    },
                    __event_emitter__=AsyncMock(),
                )
        finally:
            self.echo_constants.ECHO_SUBAGENT_CONTEXT.reset(token)

        self.assertIsInstance(result, dict)
        self.assertIn("payload", captured)

        sys_text = captured["payload"]["systemInstruction"]["parts"][0]["text"]
        caller_section = _extract_xml_section(sys_text, "caller_context")
        signatures_section = _extract_xml_section(sys_text, "available_tools_signatures")
        index_section = _extract_xml_section(sys_text, "hierarchical_domains_map")
        manuals_section = _extract_xml_section(sys_text, "preloaded_operational_manuals")

        self.assertIn("Canal ECHO multi-utilisateurs (Écho #0", caller_section)
        self.assertIn("`search_sessions_context`", signatures_section)
        self.assertIn("`read_codex`", signatures_section)

        for forbidden in ("manage_terminal", "update_meta_artifact", "delegate_to_agent", "transfer_codex"):
            self.assertNotIn(f"`{forbidden}`", signatures_section)
            self.assertIn(forbidden, caller_section)

        self.assertTrue(mock_hier_index.called)
        excluded_arg = mock_hier_index.call_args.kwargs.get("excluded_tools")
        self.assertIsInstance(excluded_arg, set)
        for forbidden in ("manage_terminal", "update_meta_artifact", "delegate_to_agent", "transfer_codex"):
            self.assertIn(forbidden, excluded_arg)
        self.assertIn("INTERDIT", index_section.upper())

        self.assertTrue(mock_resolve_guides.called)
        self.assertIsNone(mock_resolve_guides.call_args.kwargs.get("exclude_auto_domains"))
        self.assertIn("echo_ui_guide", manuals_section)

    async def test_tool_advisor_channel_partner_filters_readonly_only(self):
        tools_instance = self.generalist_tools.Tools()
        sample_registry = {
            "search_meta_artifacts": _make_tool_spec("search_meta_artifacts"),
            "search_sessions_context": _make_tool_spec("search_sessions_context"),
            "create_codex": _make_tool_spec("create_codex"),
            "save_session_context": _make_tool_spec("save_session_context"),
            "manage_terminal": _make_tool_spec("manage_terminal"),
            "tool_advisor": _make_tool_spec("tool_advisor"),
        }
        captured = {}

        async def _fake_call_cascade(**kwargs):
            captured["payload"] = kwargs["payload"]
            return (
                {"candidates": [{"content": {"parts": [{"text": "Prescription Partenaire OK"}]}}]},
                "MODEL_APOLLO",
                None,
            )

        token = self.echo_constants.ECHO_SUBAGENT_CONTEXT.set({})
        try:
            with patch(
                "echo_subagent_hub.get_chat_tools",
                return_value=sample_registry,
            ), patch.object(
                self.generalist_tools,
                "dispatch_tool_cascade",
                new=AsyncMock(side_effect=_fake_call_cascade),
            ), patch.object(
                self.EchoToolGuidesManager,
                "get_hierarchical_index",
                wraps=self.EchoToolGuidesManager.get_hierarchical_index,
            ) as mock_hier_index:
                await tools_instance.tool_advisor(
                    objective="Rechercher un méta-artéfact ou une session en lecture seule",
                    __user__={"id": "u1"},
                    __chat_id__="ch_1",
                    __metadata__={
                        "chat_id": "ch_1",
                        "_echo_channel_ctx": {
                            "role": "echo_partner",
                            "echo_number": 2,
                            "channel_id": "ch_1",
                        },
                    },
                    __event_emitter__=AsyncMock(),
                )
        finally:
            self.echo_constants.ECHO_SUBAGENT_CONTEXT.reset(token)

        self.assertIn("payload", captured)
        sys_text = captured["payload"]["systemInstruction"]["parts"][0]["text"]
        caller_section = _extract_xml_section(sys_text, "caller_context")
        signatures_section = _extract_xml_section(sys_text, "available_tools_signatures")

        self.assertIn("Partenaire privé", caller_section)
        self.assertIn("Écho #2", caller_section)
        self.assertIn("`search_meta_artifacts`", signatures_section)
        self.assertIn("`search_sessions_context`", signatures_section)

        excluded_arg = mock_hier_index.call_args.kwargs.get("excluded_tools")
        for forbidden in ("create_codex", "save_session_context", "manage_terminal"):
            self.assertNotIn(f"`{forbidden}`", signatures_section)
            self.assertIn(forbidden, caller_section)
            self.assertIn(forbidden, excluded_arg)

    async def test_tool_advisor_private_chat_keeps_full_catalog(self):
        tools_instance = self.generalist_tools.Tools()
        sample_registry = {
            "manage_terminal": _make_tool_spec("manage_terminal"),
            "update_meta_artifact": _make_tool_spec("update_meta_artifact"),
            "search_sessions_context": _make_tool_spec("search_sessions_context"),
            "tool_advisor": _make_tool_spec("tool_advisor"),
        }
        captured = {}

        async def _fake_call_cascade(**kwargs):
            captured["payload"] = kwargs["payload"]
            return (
                {"candidates": [{"content": {"parts": [{"text": "Prescription Privée OK"}]}}]},
                "MODEL_APOLLO",
                None,
            )

        token = self.echo_constants.ECHO_SUBAGENT_CONTEXT.set({})
        try:
            with patch(
                "echo_subagent_hub.get_chat_tools",
                return_value=sample_registry,
            ), patch(
                "echo_channels.resolve_active_channel_context",
                return_value=None,
            ), patch.object(
                self.generalist_tools,
                "dispatch_tool_cascade",
                new=AsyncMock(side_effect=_fake_call_cascade),
            ), patch.object(
                self.EchoToolGuidesManager,
                "get_hierarchical_index",
                wraps=self.EchoToolGuidesManager.get_hierarchical_index,
            ) as mock_hier_index:
                await tools_instance.tool_advisor(
                    objective="Comment lancer un terminal et mettre à jour un méta-artéfact ?",
                    __user__={"id": "u1"},
                    __chat_id__="chat_priv_1",
                    __metadata__={"chat_id": "chat_priv_1"},
                    __event_emitter__=AsyncMock(),
                )
        finally:
            self.echo_constants.ECHO_SUBAGENT_CONTEXT.reset(token)

        self.assertIn("payload", captured)
        sys_text = captured["payload"]["systemInstruction"]["parts"][0]["text"]
        caller_section = _extract_xml_section(sys_text, "caller_context")
        signatures_section = _extract_xml_section(sys_text, "available_tools_signatures")

        self.assertIn("Mode : Modèle principal (Orchestrateur)", caller_section)
        self.assertIn("`manage_terminal`", signatures_section)
        self.assertIn("`update_meta_artifact`", signatures_section)
        self.assertNotIn("`tool_advisor`", signatures_section)
        self.assertIsNone(mock_hier_index.call_args.kwargs.get("excluded_tools"))

    async def test_query_registry_reconciles_ssh_and_local_terminal_prefixes(self):
        registry_tools = self.query_registry_tool.Tools()
        mock_state = MagicMock()
        mock_state.get_resource.return_value = None

        with patch.object(
            self.query_registry_tool,
            "reconcile_chat_terminals_registry",
            new=AsyncMock(),
        ) as mock_reconcile, patch.object(
            self.query_registry_tool,
            "EchoStateManager",
            return_value=mock_state,
        ), patch.object(
            self.query_registry_tool.EchoCompactionEngine,
            "load_active_branch_ids",
            new=AsyncMock(return_value=[]),
        ):
            # Préfixe terminal SSH (`ssht_`)
            await registry_tools.query_registry(
                resource_id="ssht_abc12345",
                __user__={"id": "u1"},
                __metadata__={"chat_id": "c1"},
            )
            mock_reconcile.assert_awaited_once_with("u1", "c1")

            # Préfixe terminal local (`term_`)
            mock_reconcile.reset_mock()
            await registry_tools.query_registry(
                resource_id="term_abc12345",
                __user__={"id": "u1"},
                __metadata__={"chat_id": "c1"},
            )
            mock_reconcile.assert_awaited_once_with("u1", "c1")

            # Ressource non-terminal (`DOC_123`) -> pas de réconciliation
            mock_reconcile.reset_mock()
            await registry_tools.query_registry(
                resource_id="DOC_123",
                __user__={"id": "u1"},
                __metadata__={"chat_id": "c1"},
            )
            mock_reconcile.assert_not_awaited()

    def test_echo_ui_guide_no_collision_for_main_orchestrator_and_resolves_ui_queries(self) -> None:
        technical_queries = [
            ("Creer un evenement calendrier avec rappel a Noel", "ui_calendar_and_automations"),
            ("Planifier une tache cron recurrente", "ui_calendar_and_automations"),
            ("Deplacer un fichier codex vers un repertoire", "codex_management"),
            ("Executer un script python en sandbox et recuperer le resultat", "code_and_files"),
            ("Deployer un workflow n8n en daemon", "n8n_workflows"),
            ("Memoire long terme et recherche semantique", "memory_and_rag"),
            ("Rechercher des conversations passees", "ui_conversations"),
            ("Deleguer a une phalange ou une table ronde", "agent_orchestration"),
            ("Configurer une identite ou appeler un serveur mcp", "identity_and_api_mcp"),
            ("Naviguer sur une page web avec captures", "web_search_and_browsing"),
        ]
        for query, expected_domain in technical_queries:
            with self.subTest(technical_query=query, expected_domain=expected_domain):
                resolved = self.EchoToolGuidesManager.resolve_guides(
                    objective=query,
                    exclude_auto_domains=None,
                )
                self.assertIn(f'domain_id="{expected_domain}"', resolved)
                self.assertNotIn('domain_id="echo_ui_guide"', resolved)

        ui_queries = [
            "Comment regler les vannes en mode manuel",
            "Ou activer authentification llm google oauth2",
            "Comment deverrouiller un terminal en lecture seule vers agent autorise",
            "Comment fonctionne le tiroir prive et le chuchotement dans les canaux",
            "Comment partager mon nom avec le modele dans l interface",
        ]
        for query in ui_queries:
            with self.subTest(ui_query=query):
                resolved = self.EchoToolGuidesManager.resolve_guides(
                    objective=query,
                    exclude_auto_domains=None,
                )
                self.assertIn('domain_id="echo_ui_guide"', resolved)


if __name__ == "__main__":
    unittest.main()
