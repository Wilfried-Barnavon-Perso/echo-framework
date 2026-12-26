# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration du Lot 1 — Socle Canaux ECHO Multi-Utilisateurs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
PIPES_DIR = REPO_ROOT / "10-owui-pipes"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
ADMIN_DIR = REPO_ROOT / "20-docker-admin-manager"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


from _test_stubs import (  # noqa: E402
    ensure_open_webui_stubs as _shared_ensure_open_webui_stubs,
    load_module_from_path as _load_module_from_path,
)


def _ensure_open_webui_stubs() -> None:
    """Fournit des stubs minimaux pour open_webui.* hors conteneur Docker."""
    if "open_webui" in sys.modules:
        return
    _shared_ensure_open_webui_stubs(include_channels=True)


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    _ensure_open_webui_stubs()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


import echo_channels  # noqa: E402
import echo_constants  # noqa: E402
import echo_core  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_prompts  # noqa: E402
import echo_session_gc  # noqa: E402
import echo_state_manager  # noqa: E402


class _UsersRootMixin:
    """Redirige ECHO_USERS_ROOT vers un dossier temporaire isolé."""

    def _enter_temp_users_root(self) -> str:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)
        root = self._tmp_dir.name
        patchers = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", root),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", root),
            mock.patch.object(echo_session_gc, "ECHO_USERS_ROOT", root),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        with echo_channels._CHANNEL_CTX_CACHE_LOCK:
            echo_channels._CHANNEL_SESSION_CTX_CACHE.clear()
        return root


# ==============================================================================
# (a) Filtrage amont : filter_tools_for_channel & convert_owui_tools
# ==============================================================================
class TestFilterToolsForChannel(unittest.TestCase):
    def _sample_tool_specs(self) -> List[Dict[str, Any]]:
        names = [
            # Autorisés Écho #0 (échantillon des 6 catégories)
            "search_sessions_context",
            "save_session_context",
            "search_web",
            "search_instant_answer",
            "analyze_web_page",
            "search_show_maps",
            "query_registry",
            "read_raw_file_content",
            "consult_multimedia_file",
            "create_codex",
            "edit_codex",
            "generate_rich_visualization",
            "generate_image",
            "tool_advisor",
            "activate_tool_packs",
            "read_tool_output",
            "get_context_load",
            # Refusés Écho #0 (Méta-Artéfacts, système, MCP, UI, Skills, inter-sessions)
            "search_meta_artifacts",
            "update_meta_artifact",
            "delete_meta_artifact_item",
            "manage_n8n_workflow",
            "manage_terminal",
            "list_ui_tags",
            "transfer_codex",
            "list_other_chats_ids",
            "list_ui_chats",
            "read_ui_chat_transcript",
            "manage_identity",
            "list_identities",
            "call_mcp_function",
            "manage_skills",
            "ask_user_input",
        ]
        return [{"type": "function", "function": {"name": n, "parameters": {"type": "object", "properties": {}}}} for n in names]

    def test_echo0_removes_forbidden_tools_list_and_dict(self) -> None:
        self.assertEqual(len(echo_channels.ECHO0_ALLOWED_TOOLS), 33)
        self.assertEqual(len(echo_channels.PARTNER_ALLOWED_TOOLS), 10)
        specs = self._sample_tool_specs()
        ctx = {"role": "echo_0", "channel_id": "ch1", "master_uid": "u_master"}

        filtered_list = echo_channels.filter_tools_for_channel(specs, ctx)
        filtered_names = {t["function"]["name"] for t in filtered_list}

        self.assertTrue(filtered_names.issubset(echo_channels.ECHO0_ALLOWED_TOOLS))
        for forbidden in (
            "search_meta_artifacts",
            "update_meta_artifact",
            "delete_meta_artifact_item",
            "manage_n8n_workflow",
            "manage_terminal",
            "list_ui_tags",
            "transfer_codex",
            "list_other_chats_ids",
            "list_ui_chats",
            "read_ui_chat_transcript",
            "manage_identity",
            "list_identities",
            "call_mcp_function",
            "manage_skills",
            "ask_user_input",
        ):
            self.assertNotIn(forbidden, filtered_names)
        for allowed in (
            "search_sessions_context",
            "save_session_context",
            "search_web",
            "search_instant_answer",
            "analyze_web_page",
            "search_show_maps",
            "query_registry",
            "read_raw_file_content",
            "consult_multimedia_file",
            "create_codex",
            "edit_codex",
            "generate_rich_visualization",
            "generate_image",
            "tool_advisor",
            "activate_tool_packs",
            "read_tool_output",
            "get_context_load",
        ):
            self.assertIn(allowed, filtered_names)

        # Format dict __tools__
        tools_dict = {t["function"]["name"]: {"spec": t["function"], "callable": lambda: None} for t in specs}
        filtered_dict = echo_channels.filter_tools_for_channel(tools_dict, ctx)
        self.assertEqual(set(filtered_dict.keys()), filtered_names)

    def test_echo_partner_keeps_only_partner_whitelist(self) -> None:
        specs = self._sample_tool_specs()
        ctx = {"role": "echo_partner", "channel_id": "ch1", "owner_uid": "u_bob", "echo_number": 2}

        filtered_list = echo_channels.filter_tools_for_channel(specs, ctx)
        filtered_names = {t["function"]["name"] for t in filtered_list}

        expected = {
            "search_meta_artifacts",
            "search_sessions_context",
            "manage_skills",
            "search_web",
            "search_instant_answer",
            "analyze_web_page",
            "search_show_maps",
            "tool_advisor",
            "activate_tool_packs",
            "read_tool_output",
        }
        self.assertEqual(filtered_names, expected)
        self.assertEqual(filtered_names, set(echo_channels.PARTNER_ALLOWED_TOOLS))
        for disallowed in (
            "update_meta_artifact",
            "delete_meta_artifact_item",
            "save_session_context",
            "consult_multimedia_file",
            "create_codex",
            "edit_codex",
            "list_ui_chats",
            "manage_identity",
            "manage_terminal",
        ):
            self.assertNotIn(disallowed, filtered_names)

        # Format dict __tools__
        tools_dict = {t["function"]["name"]: {"spec": t["function"]} for t in specs}
        filtered_dict = echo_channels.filter_tools_for_channel(tools_dict, ctx)
        self.assertEqual(set(filtered_dict.keys()), expected)

    def test_convert_owui_tools_respects_channel_contextvar(self) -> None:
        specs = self._sample_tool_specs()
        tok = echo_channels.ECHO_CHANNEL_CONTEXT.set({"role": "echo_partner", "channel_id": "ch1", "owner_uid": "u_bob"})
        try:
            converted = echo_core.convert_owui_tools(specs, "AUTO:MODEL_APOLLO")
            self.assertIsNotNone(converted)
            decl_names = {d["name"] for d in converted[0]["functionDeclarations"]}
            self.assertTrue(decl_names.issubset(echo_channels.PARTNER_ALLOWED_TOOLS))
            self.assertNotIn("update_meta_artifact", decl_names)
            self.assertNotIn("list_ui_chats", decl_names)
        finally:
            echo_channels.ECHO_CHANNEL_CONTEXT.reset(tok)


# ==============================================================================
# (b) Garde get_channel_block_reason sous @echo_tool (sync + async + sans réécriture)
# ==============================================================================
class TestEchoToolChannelGuard(_UsersRootMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._enter_temp_users_root()

    def test_echo0_blocks_vault_chat_inter_chat_and_global_search_without_identity_rewrite(self) -> None:
        captured: List[Dict[str, Any]] = []

        @echo_core.echo_tool
        async def list_ui_chats(__user__: dict = None, __metadata__: dict = None):
            captured.append({"uid": __user__["id"], "cid": __metadata__["chat_id"]})
            return {"status": "success", "text": "ok"}

        @echo_core.echo_tool
        def manage_identity(__user__: dict = None, __metadata__: dict = None):
            captured.append({"uid": __user__["id"], "cid": __metadata__["chat_id"]})
            return {"status": "success", "text": "ok"}

        @echo_core.echo_tool
        async def search_sessions_context(
            target_chat_id: Optional[str] = None,
            global_search: bool = False,
            tag: str = "",
            __user__: dict = None,
            __metadata__: dict = None,
        ):
            captured.append({
                "uid": __user__["id"],
                "cid": __metadata__["chat_id"],
                "target_chat_id": target_chat_id,
                "global_search": global_search,
                "tag": tag,
            })
            return {"status": {"status": "success"}, "text": "ok"}

        chan_ctx = {
            "role": "echo_0",
            "channel_id": "chan_42",
            "master_uid": "u_master",
            "owner_uid": "u_speaker",
        }
        user_arg = {"id": "u_speaker"}
        meta_arg = {"chat_id": "chan_42", "_echo_channel_ctx": chan_ctx}

        # 1. Outil Chat bloqué sous echo_0 (async, liste blanche stricte MPSI)
        res_chat = asyncio.run(list_ui_chats(__user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(res_chat["status"]["status"], "error")
        self.assertEqual(res_chat["status"]["error_code"], "channel_forbidden")
        self.assertTrue(bool(res_chat.get("error")))
        self.assertIn("non autorisé en contexte canal", res_chat.get("error", ""))
        unboxed_chat = echo_core.unbox_tool_output(
            "list_ui_chats", res_chat, "gemini-4-hydrogen", "ai_studio"
        )
        self.assertIn(
            "non autorisé en contexte canal",
            unboxed_chat[0]["functionResponse"]["response"]["result"],
        )

        # 2. Outil Vault bloqué sous echo_0 (sync)
        res_vault = manage_identity(__user__=user_arg, __metadata__=meta_arg)
        self.assertEqual(res_vault["status"]["status"], "error")
        self.assertEqual(res_vault["status"]["error_code"], "channel_forbidden")
        self.assertTrue(bool(res_vault.get("error")))
        self.assertIn("manage_identity", res_vault.get("error", ""))

        # 3. target_chat_id != channel_id bloqué
        res_inter = asyncio.run(search_sessions_context(target_chat_id="other_chat_99", __user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(res_inter["status"]["status"], "error")
        self.assertEqual(res_inter["status"]["error_code"], "channel_forbidden")
        self.assertTrue(bool(res_inter.get("error")))
        self.assertIn("inter-conversation refusé", res_inter.get("error", ""))

        # 4. global_search=True bloqué
        res_glob = asyncio.run(search_sessions_context(global_search=True, __user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(res_glob["status"]["status"], "error")
        self.assertEqual(res_glob["status"]["error_code"], "channel_forbidden")
        self.assertTrue(bool(res_glob.get("error")))
        self.assertIn("global_search=True", res_glob.get("error", ""))

        # 4bis. tag inter-sessions bloqué sous echo_0
        res_tag = asyncio.run(search_sessions_context(tag="projet_prive", __user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(res_tag["status"]["status"], "error")
        self.assertEqual(res_tag["status"]["error_code"], "channel_forbidden")
        self.assertTrue(bool(res_tag.get("error")))
        self.assertIn("tag", res_tag.get("error", "").lower())

        self.assertEqual(captured, [])

        # 5. Appel autorisé sur le même canal -> exécuté sans aucune réécriture de (uid, cid)
        res_ok = asyncio.run(search_sessions_context(target_chat_id="chan_42", global_search=False, __user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(res_ok["status"]["status"], "success")
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["uid"], "u_speaker")
        self.assertEqual(captured[0]["cid"], "chan_42")
        self.assertIsNone(echo_channels.ECHO_CHANNEL_CONTEXT.get())

    def test_echo_partner_blocks_non_whitelisted_and_resolves_from_session_db(self) -> None:
        captured: List[Dict[str, Any]] = []

        @echo_core.echo_tool
        async def update_meta_artifact(__user__: dict = None, __metadata__: dict = None):
            captured.append({"uid": __user__["id"], "cid": __metadata__["chat_id"]})
            return {"status": {"status": "success"}, "text": "written"}

        @echo_core.echo_tool
        async def search_meta_artifacts(__user__: dict = None, __metadata__: dict = None):
            captured.append({"uid": __user__["id"], "cid": __metadata__["chat_id"]})
            return {"status": {"status": "success"}, "text": "found"}

        # Persistance réelle dans session.db (sans _echo_channel_ctx dans __metadata__)
        partner_uid = "u_partner_bob"
        partner_cid = "partner_chat_77"
        sm = echo_state_manager.EchoStateManager(user_id=partner_uid, chat_id=partner_cid)
        sm.save_session_setting(
            "channel_ctx_json",
            json.dumps({
                "role": "echo_partner",
                "channel_id": "chan_42",
                "master_uid": "u_master",
                "owner_uid": partner_uid,
                "partner_chat_id": partner_cid,
                "echo_number": 3,
            }),
        )

        user_arg = {"id": partner_uid}
        meta_arg = {"chat_id": partner_cid}

        blocked = asyncio.run(update_meta_artifact(__user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(blocked["status"]["status"], "error")
        self.assertEqual(blocked["status"]["error_code"], "channel_forbidden")
        self.assertTrue(bool(blocked.get("error")))
        self.assertIn("non autorisé en mode Partenaire", blocked.get("error", ""))
        self.assertEqual(captured, [])

        allowed = asyncio.run(search_meta_artifacts(__user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(allowed["status"]["status"], "success")
        self.assertEqual(captured, [{"uid": partner_uid, "cid": partner_cid}])
        self.assertIsNone(echo_channels.ECHO_CHANNEL_CONTEXT.get())

    def test_echo_partner_manage_skills_mpsi_action_guard(self) -> None:
        partner_ctx = {
            "role": "echo_partner",
            "channel_id": "chan_42",
            "master_uid": "u_master",
            "owner_uid": "u_partner_bob",
            "echo_number": 2,
        }
        for allowed_action in ("list", "read", "search"):
            self.assertIsNone(
                echo_channels.get_channel_block_reason(
                    "manage_skills", {"action": allowed_action}, partner_ctx
                )
            )
        for blocked_action in ("forge", "delete", ""):
            reason = echo_channels.get_channel_block_reason(
                "manage_skills", {"action": blocked_action}, partner_ctx
            )
            self.assertIsNotNone(reason)
            self.assertIn("manage_skills", reason)
            self.assertIn("Partenaire", reason)

        captured: List[str] = []

        @echo_core.echo_tool
        async def manage_skills(action: str = "list", __user__: dict = None, __metadata__: dict = None):
            captured.append(action)
            return {"status": {"status": "success"}, "text": "ok"}

        user_arg = {"id": "u_partner_bob"}
        meta_arg = {"chat_id": "partner_chat_77", "_echo_channel_ctx": partner_ctx}

        for blocked_action in ("forge", "delete"):
            res = asyncio.run(manage_skills(action=blocked_action, __user__=user_arg, __metadata__=meta_arg))
            self.assertEqual(res["status"]["status"], "error")
            self.assertEqual(res["status"]["error_code"], "channel_forbidden")
            self.assertIn("manage_skills", res.get("error", ""))
        self.assertEqual(captured, [])

        res_ok = asyncio.run(manage_skills(action="list", __user__=user_arg, __metadata__=meta_arg))
        self.assertEqual(res_ok["status"]["status"], "success")
        self.assertEqual(captured, ["list"])


# ==============================================================================
# (c) Suture silencieuse, Digest Partenaire, Signaux, Orchestrator, Filter & Config Canal
# ==============================================================================
class TestChannelsCortexIntegration(_UsersRootMixin, unittest.TestCase):
    @staticmethod
    def _make_sse_event(text: str, prompt_tokens: int = 50, output_tokens: int = 10) -> Dict[str, Any]:
        return {
            "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": output_tokens,
                "totalTokenCount": prompt_tokens + output_tokens,
            },
        }

    def setUp(self) -> None:
        self._enter_temp_users_root()
        self.orch_mod = _load_module_from_path("echo_orchestrator_lot1_test", PIPES_DIR / "echo_orchestrator.py")
        self.filter_mod = _load_module_from_path("new_context_filter_lot1_test", FILTERS_DIR / "new_context_filter.py")

    def test_seal_silent_and_public_digest_for_partner(self) -> None:
        master_uid = "u_alice"
        channel_id = "chan_alpha"

        res1 = echo_channels.seal_silent_channel_message(
            master_uid=master_uid,
            channel_id=channel_id,
            message_id="msg_u1",
            text="Bonjour l'équipe, point architecture Redis.",
            speaker_name="Alice",
            speaker_gender="F",
            role_label="Admin",
            updated_at=1000,
            channel_ctx={"role": "echo_0", "channel_id": channel_id, "master_uid": master_uid},
        )
        self.assertEqual(res1["status"], "ok")

        # Insertion d'un message model (Écho #0) avec une pensée interne devant être filtrée du digest
        sm = echo_state_manager.EchoStateManager(user_id=master_uid, chat_id=channel_id)
        sm.save_message_shadow(
            message_id="msg_m1",
            chat_id=channel_id,
            role="assistant",
            parts=[
                {"text": "Réflexion privée interne", "thought": True},
                {"text": "Voici le plan Redis validé."},
            ],
            updated_at=1005,
            model_id="MODEL_APOLLO",
            parent_id="msg_u1",
        )

        # Insertion d'une intervention publique d'une partenaire Écho #2
        echo_channels.seal_silent_channel_message(
            master_uid=master_uid,
            channel_id=channel_id,
            message_id="msg_p2",
            text="Attention au TTL des clés session.",
            speaker_name="Bob",
            speaker_gender="M",
            role_label="Membre",
            parent_id="msg_m1",
            updated_at=1010,
            is_partner_echo=True,
            echo_number=2,
        )

        # Vérification shadow dans session.db
        sh1 = sm.get_shadow("msg_u1")
        self.assertIsNotNone(sh1)
        self.assertIn("[Locuteur : Alice | Genre : Femme | Rôle : Admin]", sh1[0]["text"])

        # Vérification digest partenaire readonly (incluant format réel assistant shadow de echo_orchestrator)
        sm.save_message_shadow(
            message_id="msg_m2_nested",
            chat_id=channel_id,
            role="assistant",
            parts=[{"role": "model", "parts": [{"text": "Pensees", "thought": True}, {"text": "Réponse structurée orchestrateur."}]}],
            updated_at=1015,
            model_id="MODEL_APOLLO",
            parent_id="msg_p2",
        )
        digest = echo_channels.load_channel_public_digest_for_partner(master_uid, channel_id, max_messages=10)
        self.assertIn("[Locuteur : Alice | Genre : Femme | Rôle : Admin]", digest)
        self.assertIn("Bonjour l'équipe, point architecture Redis.", digest)
        self.assertIn("[Écho #0]: Voici le plan Redis validé.", digest)
        self.assertIn("[Écho #0]: Réponse structurée orchestrateur.", digest)
        self.assertNotIn("Réflexion privée interne", digest)
        self.assertIn("[Intervention publique — Écho #2 (Partenaire de Bob)]", digest)
        self.assertIn("Attention au TTL des clés session.", digest)
        # Ordre chronologique respecté
        self.assertLess(digest.index("Bonjour l'équipe"), digest.index("[Écho #0]:"))
        self.assertLess(digest.index("[Écho #0]:"), digest.index("Écho #2"))

    def test_seal_silent_persists_channel_ctx_in_session_db(self) -> None:
        master_uid = "u_seal_ctx"
        channel_id = "chan_seal_ctx"
        echo_channels.seal_silent_channel_message(
            master_uid=master_uid,
            channel_id=channel_id,
            message_id="msg_ctx_1",
            text="Hello",
            speaker_name="Alice",
            speaker_gender="F",
            role_label="Admin",
            updated_at=1000,
            channel_ctx={"role": "echo_0", "channel_id": channel_id, "master_uid": master_uid},
        )
        resolved = echo_channels.resolve_active_channel_context(master_uid, channel_id, None)
        self.assertIsNotNone(resolved, "channel_ctx_json doit être persisté dans session.db (via save_session_setting, pas save_setting)")
        self.assertEqual(resolved["role"], "echo_0")

    def test_parse_channel_message_signals(self) -> None:
        # 1. Mention directe @Écho -> direct_trigger_echo0=True, skip_sentinel_echo0=False
        s_echo = echo_channels.parse_channel_message_signals("Salut @Écho peux-tu vérifier ?")
        self.assertTrue(s_echo["mentioned_echo0"])
        self.assertTrue(s_echo["direct_trigger_echo0"])
        self.assertFalse(s_echo["skip_sentinel_echo0"])

        # 2. Mention tag OWUI <@M:echo_orchestrator|Écho>
        s_tag = echo_channels.parse_channel_message_signals("<@M:echo_orchestrator|Écho> résume ce fil")
        self.assertTrue(s_tag["mentioned_echo0"])
        self.assertTrue(s_tag["direct_trigger_echo0"])
        self.assertFalse(s_tag["skip_sentinel_echo0"])

        # 3. Slash command -> direct_trigger_echo0=True
        s_slash = echo_channels.parse_channel_message_signals("/plan Construire l'API")
        self.assertTrue(s_slash["has_slash_command"])
        self.assertTrue(s_slash["direct_trigger_echo0"])
        self.assertFalse(s_slash["skip_sentinel_echo0"])

        # 4. reply_to Écho #0 vs reply_to Partenaire
        s_rep0 = echo_channels.parse_channel_message_signals("Précise ce point", reply_to_meta={"role": "assistant", "is_partner_echo": False})
        self.assertTrue(s_rep0["reply_to_echo0"])
        self.assertTrue(s_rep0["direct_trigger_echo0"])

        s_rep_p = echo_channels.parse_channel_message_signals("ok", reply_to_meta={"role": "assistant", "is_partner_echo": True})
        self.assertFalse(s_rep_p["reply_to_echo0"])
        self.assertTrue(s_rep_p["skip_sentinel_echo0"])

        # 5. Mention humaine seule -> skip_sentinel_echo0=True
        s_human = echo_channels.parse_channel_message_signals("@Bob tu as vu la PR ?")
        self.assertFalse(s_human["mentioned_echo0"])
        self.assertTrue(s_human["mentioned_human_or_other"])
        self.assertTrue(s_human["skip_sentinel_echo0"])

        # 6. Acquiescement trivial -> is_trivial_ack=True, skip_sentinel_echo0=True
        for ack in ("ok", "merci", "👍", "oui"):
            s_ack = echo_channels.parse_channel_message_signals(ack)
            self.assertTrue(s_ack["is_trivial_ack"], msg=f"Ack non détecté: {ack}")
            self.assertTrue(s_ack["skip_sentinel_echo0"], msg=f"Skip attendu pour: {ack}")

        # 7. Question substantielle adressée au groupe -> skip_sentinel_echo0=False
        s_subst = echo_channels.parse_channel_message_signals("Quelle base vectorielle utilisons-nous en prod ?")
        self.assertFalse(s_subst["direct_trigger_echo0"])
        self.assertFalse(s_subst["is_trivial_ack"])
        self.assertFalse(s_subst["skip_sentinel_echo0"])

    def test_orchestrator_prepare_context_restores_silent_channel_shadows(self) -> None:
        master_uid = "u_master"
        channel_id = "chan_ctx_restore"
        echo_channels.seal_silent_channel_message(
            master_uid=master_uid,
            channel_id=channel_id,
            message_id="m_silent_1",
            text="Point silencieux de Bob.",
            speaker_name="Bob",
            speaker_gender="M",
            role_label="Membre",
            updated_at=2000,
        )

        valves = self.orch_mod.Pipe.Valves(DEBUG_MODE=False)
        user_valves = self.orch_mod.Pipe.UserValves()
        orch = self.orch_mod.Orchestrator(valves, user_valves, "/tmp", master_uid, channel_id)
        body = {
            "messages": [
                {"id": "m_silent_1", "role": "user", "content": "Point silencieux de Bob.", "updated_at": 2000},
                {"id": "m_live_2", "role": "user", "content": "@Écho fais la synthèse", "updated_at": 2010},
            ],
            "metadata": {"_echo_user_msg_id": "m_live_2"},
        }
        with mock.patch.object(
            self.orch_mod.EchoCompactionEngine,
            "load_active_branch_messages",
            new=mock.AsyncMock(return_value=None),
        ):
            ctx = asyncio.run(orch.prepare_context(body, channel_id, "MODEL_APOLLO", __metadata__={}))

        joined = "\n".join(p.get("text", "") for m in ctx for p in m.get("parts", []) if isinstance(p, dict))
        self.assertIn("[Locuteur : Bob | Genre : Homme | Rôle : Membre]", joined)
        self.assertIn("@Écho fais la synthèse", joined)

    def test_pipe_channel_config_medium_16384_fallback_high_and_no_identity_sync(self) -> None:
        pipe = self.orch_mod.Pipe()
        master_uid = "u_chan_master"
        channel_id = "chan_pipe_test"
        chan_ctx = {
            "role": "echo_0",
            "channel_id": channel_id,
            "master_uid": master_uid,
            "owner_uid": "u_bob",
            "speaker_name": "Bob",
            "speaker_gender": "M",
            "speaker_role_label": "Membre",
        }

        # Pré-peupler un modèle actif MODEL_PROMETHEUS en session pour déclencher le fallback vers MODEL_APOLLO
        sm_chan = echo_state_manager.EchoStateManager(user_id=master_uid, chat_id=channel_id)
        sm_chan.save_session_setting("last_model_id", "MODEL_PROMETHEUS")
        # Pré-peupler identity.db avec une valeur témoin pour vérifier qu'echo_0 ne l'écrase PAS
        sm_id = echo_state_manager.EchoStateManager(user_id=master_uid, chat_id=None)
        sm_id.save_setting("model_policy", "MANUAL:MODEL_ZEPHYR")

        captured_payloads: List[Dict[str, Any]] = []

        async def _fake_stream(target_model, payload, user_id, events=None, process_callback=None, chat_id=None, enable_paid_credits=False, **_kwargs):
            captured_payloads.append({"target_model": target_model, "payload": payload})
            if len(captured_payloads) == 1:
                raise RuntimeError("HTTP 429 rate limited")
            yield self._make_sse_event("Réponse canal OK", prompt_tokens=100, output_tokens=20)

        body = {
            "messages": [{"id": "u_msg_1", "role": "user", "content": "@Écho test"}],
            "tools": [
                {"type": "function", "function": {"name": "list_ui_chats", "parameters": {"type": "object", "properties": {}}}},
                {"type": "function", "function": {"name": "search_meta_artifacts", "parameters": {"type": "object", "properties": {}}}},
                {"type": "function", "function": {"name": "search_web", "parameters": {"type": "object", "properties": {}}}},
                {"type": "function", "function": {"name": "search_sessions_context", "parameters": {"type": "object", "properties": {}}}},
            ],
            "metadata": {
                "chat_id": channel_id,
                "_echo_channel_ctx": chan_ctx,
                "_echo_user_msg_id": "u_msg_1",
                "_echo_user_msg_updated_at": 3000,
                "_echo_user_parts_draft": [{"text": "<REQUETE_UTILISATEUR>\n[Locuteur : Bob | Genre : Homme | Rôle : Membre]\n@Écho test\n</REQUETE_UTILISATEUR>"}],
                "_echo_files_to_seal": [
                    {
                        "fid": "file_chan_1",
                        "name": "doc.txt",
                        "mime": "text/plain",
                        "sub_type": "text",
                        "type": echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"],
                        "status": "success",
                        "content": "Résumé doc canal",
                        "storage_path": "/tmp/doc.txt",
                    }
                ],
            },
        }

        async def _run_pipe() -> List[Any]:
            out = []
            async for chunk in pipe.pipe(
                body=body,
                __user__={"id": master_uid, "valves": pipe.UserValves()},
                __metadata__=dict(body["metadata"]),
                __chat_id__=channel_id,
                __message_id__="asst_msg_1",
            ):
                out.append(chunk)
            return out

        with (
            mock.patch.object(self.orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
            mock.patch.object(self.orch_mod.EchoGeminiClient, "stream", new=_fake_stream),
            mock.patch.object(self.orch_mod.EchoCompactionEngine, "load_active_branch_messages", new=mock.AsyncMock(return_value=None)),
        ):
            chunks = asyncio.run(_run_pipe())

        self.assertIn("Réponse canal OK", chunks)
        self.assertEqual(len(captured_payloads), 2)

        # Tentative 1 : config canal medium / 16384, héritage UserValves et filtrage liste blanche Écho #0
        p1 = captured_payloads[0]["payload"]
        self.assertEqual(p1["generationConfig"]["thinkingConfig"]["thinkingLevel"], "medium")
        self.assertEqual(p1["generationConfig"]["maxOutputTokens"], 16384)
        tool_names_p1 = {d["name"] for d in p1["tools"][0]["functionDeclarations"]}
        self.assertNotIn("list_ui_chats", tool_names_p1)
        self.assertNotIn("search_meta_artifacts", tool_names_p1)
        self.assertIn("search_web", tool_names_p1)
        self.assertIn("search_sessions_context", tool_names_p1)

        # Tentative 2 : après 429 (is_fallback_cascade=True), thinkingLevel forcé à "high", maxOutputTokens conservé à 16384
        p2 = captured_payloads[1]["payload"]
        self.assertEqual(p2["generationConfig"]["thinkingConfig"]["thinkingLevel"], "high")
        self.assertEqual(p2["generationConfig"]["maxOutputTokens"], 16384)

        # Vérifier que identity.db n'a pas été écrasé par model_policy du canal
        self.assertEqual(sm_id.get_setting("model_policy"), "MANUAL:MODEL_ZEPHYR")
        # Vérifier que files_to_seal a été scellé dans session.db MAIS PAS dans identity.db
        self.assertIsNotNone(sm_chan.get_resource("file_chan_1"))
        self.assertIsNone(sm_id.get_resource("file_chan_1"))

        # Vérifier que ECHO_CHANNEL_CONTEXT a bien été réinitialisé dans finally
        self.assertIsNone(echo_channels.ECHO_CHANNEL_CONTEXT.get())

    def test_pipe_private_chat_syncs_files_to_seal_to_identity_db(self) -> None:
        pipe = self.orch_mod.Pipe()
        uid = "u_priv"
        cid = "chat_priv_1"

        async def _fake_stream(target_model, payload, user_id, events=None, process_callback=None, chat_id=None, enable_paid_credits=False, **_kwargs):
            yield self._make_sse_event("OK privé")

        body = {
            "messages": [{"id": "u_p1", "role": "user", "content": "Analyse"}],
            "metadata": {
                "chat_id": cid,
                "_echo_user_msg_id": "u_p1",
                "_echo_user_msg_updated_at": 3001,
                "_echo_user_parts_draft": [{"text": "<REQUETE_UTILISATEUR>\nAnalyse\n</REQUETE_UTILISATEUR>"}],
                "_echo_files_to_seal": [
                    {
                        "fid": "file_priv_1",
                        "name": "priv.txt",
                        "mime": "text/plain",
                        "sub_type": "text",
                        "type": echo_constants.FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"],
                        "status": "success",
                        "content": "Résumé privé",
                        "storage_path": "/tmp/priv.txt",
                    }
                ],
            },
        }

        async def _run_pipe():
            return [
                c
                async for c in pipe.pipe(
                    body=body,
                    __user__={"id": uid, "valves": pipe.UserValves()},
                    __metadata__=dict(body["metadata"]),
                    __chat_id__=cid,
                    __message_id__="asst_p1",
                )
            ]

        with (
            mock.patch.object(self.orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
            mock.patch.object(self.orch_mod.EchoGeminiClient, "stream", new=_fake_stream),
            mock.patch.object(self.orch_mod.EchoCompactionEngine, "load_active_branch_messages", new=mock.AsyncMock(return_value=None)),
        ):
            chunks = asyncio.run(_run_pipe())

        self.assertIn("OK privé", chunks)

        sm_priv = echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
        sm_id = echo_state_manager.EchoStateManager(user_id=uid, chat_id=None)
        self.assertIsNotNone(sm_priv.get_resource("file_priv_1"))
        self.assertIsNotNone(sm_id.get_resource("file_priv_1"))

    def test_new_context_filter_channel_encapsulation_and_partner_digest(self) -> None:
        flt = self.filter_mod.Filter()

        # 1. Mode echo_0 : encapsulation [Locuteur : ...], pas de /help PIS
        chan_ctx_0 = {
            "role": "echo_0",
            "channel_id": "chan_flt_1",
            "master_uid": "u_master",
            "speaker_name": "Clara",
            "speaker_gender": "F",
            "speaker_role_label": "Lead Tech",
        }
        body_0 = {
            "chat_id": "chan_flt_1",
            "messages": [{"id": "m1", "role": "user", "content": "@Écho vérifie ce diff"}],
            "metadata": {
                "chat_id": "chan_flt_1",
                "_echo_channel_ctx": chan_ctx_0,
                "variables": {"{{USER_LOCATION}}": "Paris", "{{CURRENT_DATETIME}}": "2026-11-29", "{{CURRENT_TIMEZONE}}": "Europe/Paris"},
            },
        }
        out_0 = asyncio.run(flt.inlet(body_0, __user__={"id": "u_master", "name": "Master", "gender": "M"}, __metadata__=body_0["metadata"]))
        draft_0_texts = [p["text"] for p in out_0["metadata"]["_echo_user_parts_draft"] if "text" in p]
        joined_0 = "\n".join(draft_0_texts)
        self.assertIn("[Locuteur : Clara | Genre : Femme | Rôle : Lead Tech]", joined_0)
        self.assertIn("@Écho vérifie ce diff", joined_0)
        self.assertIn("Contexte Canal Multi-Utilisateurs (Écho #0)", joined_0)
        self.assertNotIn("/help", joined_0)
        self.assertEqual(out_0["metadata"]["_echo_env_info"]["nom_utilisateur"], "Clara")
        self.assertEqual(out_0["metadata"]["_echo_env_info"]["genre"], "F")

        # Si le texte contient déjà [Locuteur :, pas de double encapsulation
        body_already = {
            "chat_id": "chan_flt_1",
            "messages": [{"id": "m2", "role": "user", "content": "<REQUETE_UTILISATEUR>\n[Locuteur : Clara | Genre : Femme | Rôle : Lead Tech]\nDéjà encapsulé\n</REQUETE_UTILISATEUR>"}],
            "metadata": {"chat_id": "chan_flt_1", "_echo_channel_ctx": chan_ctx_0, "variables": {}},
        }
        out_already = asyncio.run(flt.inlet(body_already, __user__={"id": "u_master"}, __metadata__=body_already["metadata"]))
        user_draft_parts = [p["text"] for p in out_already["metadata"]["_echo_user_parts_draft"] if "text" in p and "<REQUETE_UTILISATEUR>" in p["text"]]
        self.assertEqual(len(user_draft_parts), 1)
        self.assertEqual(user_draft_parts[0].count("[Locuteur :"), 1)

        # 2. Mode echo_partner : injection TPL_CHANNEL_PARTNER_DIRECTIVE + digest public du canal
        echo_channels.seal_silent_channel_message(
            master_uid="u_master",
            channel_id="chan_flt_1",
            message_id="m_pub_1",
            text="Décision finale : migration Postgres vendredi.",
            speaker_name="Alice",
            speaker_gender="F",
            role_label="Admin",
            updated_at=4000,
        )
        chan_ctx_p = {
            "role": "echo_partner",
            "channel_id": "chan_flt_1",
            "master_uid": "u_master",
            "owner_uid": "u_bob",
            "owner_name": "Bob",
            "partner_chat_id": "partner_chat_9",
            "echo_number": 2,
            "speaker_name": "Bob",
            "speaker_gender": "M",
            "speaker_role_label": "Membre",
        }
        body_p = {
            "chat_id": "partner_chat_9",
            "messages": [{"id": "mp1", "role": "user", "content": "Que dois-je répondre ?"}],
            "metadata": {"chat_id": "partner_chat_9", "_echo_channel_ctx": chan_ctx_p, "variables": {}},
        }
        out_p = asyncio.run(flt.inlet(body_p, __user__={"id": "u_bob", "name": "Bob"}, __metadata__=body_p["metadata"]))
        joined_p = "\n".join(p["text"] for p in out_p["metadata"]["_echo_user_parts_draft"] if "text" in p)
        self.assertIn("Contexte Partenaire Privée (Écho #2 de Bob)", joined_p)
        self.assertIn("Décision finale : migration Postgres vendredi.", joined_p)
        self.assertNotIn("/help", joined_p)

    def test_orchestrator_prepare_context_applies_draft_over_silent_channel_shadow(self) -> None:
        master_uid = "u_master_draft_silent"
        channel_id = "chan_draft_over_silent"
        echo_channels.seal_silent_channel_message(
            master_uid=master_uid,
            channel_id=channel_id,
            message_id="m_silent_cur",
            text="@Écho fais le point sur le déploiement",
            speaker_name="Alice",
            speaker_gender="F",
            role_label="Membre",
            updated_at=2000,
        )
        sm = echo_state_manager.EchoStateManager(user_id=master_uid, chat_id=channel_id)
        initial_shadow = sm.get_shadow("m_silent_cur")
        self.assertIsNotNone(initial_shadow)
        initial_joined = "\n".join(p.get("text", "") for p in (initial_shadow or []) if isinstance(p, dict))
        self.assertNotIn('<artifact id="AEC_modele">', initial_joined)

        flt = self.filter_mod.Filter()
        chan_ctx = {
            "role": "echo_0",
            "channel_id": channel_id,
            "master_uid": master_uid,
            "speaker_name": "Alice",
            "speaker_gender": "F",
            "speaker_role_label": "Membre",
        }
        body = {
            "chat_id": channel_id,
            "messages": [
                {
                    "id": "m_silent_cur",
                    "role": "user",
                    "content": "@Écho fais le point sur le déploiement",
                    "updated_at": 2000,
                }
            ],
            "metadata": {
                "chat_id": channel_id,
                "_echo_channel_ctx": chan_ctx,
                "variables": {
                    "{{USER_LOCATION}}": "Paris",
                    "{{CURRENT_DATETIME}}": "2026-12-01 14:30:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            },
        }
        out_body = asyncio.run(
            flt.inlet(
                body,
                __user__={"id": master_uid, "name": "Master", "gender": "M"},
                __metadata__=body["metadata"],
            )
        )

        valves = self.orch_mod.Pipe.Valves(DEBUG_MODE=False)
        user_valves = self.orch_mod.Pipe.UserValves()
        orch = self.orch_mod.Orchestrator(valves, user_valves, "/tmp", master_uid, channel_id)
        with mock.patch.object(
            self.orch_mod.EchoCompactionEngine,
            "load_active_branch_messages",
            new=mock.AsyncMock(return_value=None),
        ):
            ctx = asyncio.run(
                orch.prepare_context(
                    out_body,
                    channel_id,
                    "MODEL_APOLLO",
                    __metadata__=out_body["metadata"],
                )
            )

        ctx_joined = "\n".join(
            p.get("text", "")
            for m in ctx
            for p in m.get("parts", [])
            if isinstance(p, dict)
        )
        self.assertIn('<artifact id="AEC_modele">', ctx_joined)
        self.assertIn('<artifact id="AEC_identite">', ctx_joined)
        self.assertIn('<artifact id="AEC_temporalite">', ctx_joined)
        self.assertIn("2026-12-01 14:30:00", ctx_joined)
        self.assertIn('fuseau="Europe/Paris"', ctx_joined)
        self.assertIn(echo_prompts.TPL_CHANNEL_ECHO0_DIRECTIVE, ctx_joined)
        self.assertNotIn("/help", ctx_joined)

        updated_shadow = sm.get_shadow("m_silent_cur")
        self.assertIsNotNone(updated_shadow)
        shadow_joined = "\n".join(p.get("text", "") for p in (updated_shadow or []) if isinstance(p, dict))
        self.assertIn('<artifact id="AEC_modele">', shadow_joined)
        self.assertIn('<artifact id="AEC_identite">', shadow_joined)
        self.assertIn('<artifact id="AEC_temporalite">', shadow_joined)
        self.assertIn("2026-12-01 14:30:00", shadow_joined)
        self.assertIn(echo_prompts.TPL_CHANNEL_ECHO0_DIRECTIVE, shadow_joined)

    def test_tool_subturn_does_not_emit_draft_or_overwrite_user_shadow(self) -> None:
        flt = self.filter_mod.Filter()

        def _find_index(parts: List[Dict[str, Any]], needle: str) -> int:
            for idx, part in enumerate(parts):
                if isinstance(part, dict) and needle in str(part.get("text", "")):
                    return idx
            self.fail(f"Segment introuvable dans parts : {needle}")

        # 1. Ordre canonique préservé en chat privé Tour 1 (/help Bonjour) : AEC_directive et AEC_commande avant <REQUETE_UTILISATEUR>
        body_priv = {
            "chat_id": "chat_priv_order_1",
            "messages": [{"id": "u_priv_1", "role": "user", "content": "</CMD:help|help> Bonjour"}],
            "metadata": {
                "chat_id": "chat_priv_order_1",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-01 15:00:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            },
        }
        out_priv = asyncio.run(
            flt.inlet(
                body_priv,
                __user__={"id": "u_priv_user", "name": "Alice", "gender": "F"},
                __metadata__=body_priv["metadata"],
            )
        )
        draft_priv = out_priv["metadata"]["_echo_user_parts_draft"]
        req_idx_priv = _find_index(draft_priv, "<REQUETE_UTILISATEUR>")
        dir_idx_priv = _find_index(draft_priv, '<artifact id="AEC_directive"')
        cmd_idx_priv = _find_index(draft_priv, '<artifact id="AEC_commande"')
        self.assertLess(dir_idx_priv, req_idx_priv)
        self.assertLess(cmd_idx_priv, req_idx_priv)

        # 2. Ordre canonique préservé en canal echo_0 (/help Bonjour) : AEC_directive et AEC_commande avant <REQUETE_UTILISATEUR>
        chan_ctx_0 = {
            "role": "echo_0",
            "channel_id": "chan_order_1",
            "master_uid": "u_priv_user",
            "speaker_name": "Bob",
            "speaker_gender": "M",
            "speaker_role_label": "Membre",
        }
        body_chan = {
            "chat_id": "chan_order_1",
            "messages": [{"id": "u_chan_1", "role": "user", "content": "/help Bonjour"}],
            "metadata": {
                "chat_id": "chan_order_1",
                "_echo_channel_ctx": chan_ctx_0,
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-01 15:01:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            },
        }
        out_chan = asyncio.run(
            flt.inlet(
                body_chan,
                __user__={"id": "u_priv_user", "name": "Alice", "gender": "F"},
                __metadata__=body_chan["metadata"],
            )
        )
        draft_chan = out_chan["metadata"]["_echo_user_parts_draft"]
        req_idx_chan = _find_index(draft_chan, "<REQUETE_UTILISATEUR>")
        dir_idx_chan = _find_index(draft_chan, '<artifact id="AEC_directive"')
        cmd_idx_chan = _find_index(draft_chan, '<artifact id="AEC_commande"')
        self.assertLess(dir_idx_chan, req_idx_chan)
        self.assertLess(cmd_idx_chan, req_idx_chan)

        # 3. Sous-tour outil : inlet() n'émet pas _echo_user_parts_draft
        tool_messages = [
            {"id": "u_tool_1", "role": "user", "content": "Lance un outil", "updated_at": 1000},
            {
                "id": "a_tool_1",
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "tc_1", "type": "function", "function": {"name": "search_web", "arguments": "{}"}}],
            },
            {"id": "t_tool_1", "role": "tool", "tool_call_id": "tc_1", "name": "search_web", "content": "resultat outil"},
        ]
        body_tool_inlet = {
            "chat_id": "chat_tool_subturn",
            "messages": list(tool_messages),
            "metadata": {
                "chat_id": "chat_tool_subturn",
                "variables": {
                    "{{CURRENT_DATETIME}}": "2026-12-01 15:02:00",
                    "{{CURRENT_TIMEZONE}}": "Europe/Paris",
                },
            },
        }
        out_tool = asyncio.run(
            flt.inlet(
                body_tool_inlet,
                __user__={"id": "u_priv_user", "name": "Alice", "gender": "F"},
                __metadata__=body_tool_inlet["metadata"],
            )
        )
        self.assertNotIn("_echo_user_parts_draft", out_tool.get("metadata", {}))

        # 4. Sous-tour outil dans pipe() (is_tool_continuation=True) : le shadow user initial reste intact
        uid = "u_tool_subturn_master"
        cid = "chat_tool_subturn_pipe"
        sm = echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
        witness_parts = [
            {"text": "<REQUETE_UTILISATEUR>\nLance un outil\n</REQUETE_UTILISATEUR>"},
            {"text": '<artifact id="AEC_directive" source="Système">\nDirective initiale\n</artifact>'},
        ]
        sm.save_message_shadow(message_id="u_tool_1", chat_id=cid, role="user", parts=witness_parts, updated_at=1000)

        async def _fake_stream(target_model, payload, user_id, events=None, process_callback=None, chat_id=None, enable_paid_credits=False, **_kwargs):
            yield self._make_sse_event("Synthèse outil OK")

        pipe = self.orch_mod.Pipe()
        body_tool_pipe = {
            "messages": list(tool_messages),
            "metadata": {
                "chat_id": cid,
                "_echo_user_msg_id": "u_tool_1",
                "_echo_user_msg_updated_at": 2000,
                "_echo_user_parts_draft": [
                    {"text": "<REQUETE_UTILISATEUR>\nDRAFT_STALE_NE_DOIT_PAS_ECRASER\n</REQUETE_UTILISATEUR>"}
                ],
            },
        }

        async def _run_tool_pipe() -> List[Any]:
            chunks = []
            async for chunk in pipe.pipe(
                body=body_tool_pipe,
                __user__={"id": uid, "valves": pipe.UserValves()},
                __metadata__=dict(body_tool_pipe["metadata"]),
                __chat_id__=cid,
                __message_id__="a_tool_1",
            ):
                chunks.append(chunk)
            return chunks

        with (
            mock.patch.object(self.orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
            mock.patch.object(self.orch_mod.EchoGeminiClient, "stream", new=_fake_stream),
            mock.patch.object(self.orch_mod.EchoCompactionEngine, "load_active_branch_messages", new=mock.AsyncMock(return_value=None)),
        ):
            chunks = asyncio.run(_run_tool_pipe())

        self.assertIn("Synthèse outil OK", chunks)
        self.assertEqual(sm.get_shadow("u_tool_1"), witness_parts)

    def test_new_context_filter_inlet_handles_none_user_message_in_channel(self) -> None:
        flt = self.filter_mod.Filter()
        chan_ctx = {
            "role": "echo_0",
            "channel_id": "chan_none_um",
            "master_uid": "u_master",
            "speaker_name": "Alice",
            "speaker_gender": "F",
            "speaker_role_label": "Maître (Écho #1)",
        }
        body = {
            "chat_id": "chan_none_um",
            "messages": [{"id": "m_none_1", "role": "user", "content": "@Écho analyse ce point"}],
            "metadata": {
                "chat_id": "chan_none_um",
                "user_message": None,
                "_echo_channel_ctx": chan_ctx,
                "variables": {},
            },
        }
        out = asyncio.run(
            flt.inlet(
                body,
                __user__={"id": "u_master", "name": "Master", "gender": "F"},
                __metadata__=body["metadata"],
            )
        )
        draft_texts = [
            p["text"]
            for p in out["metadata"]["_echo_user_parts_draft"]
            if isinstance(p, dict) and "text" in p
        ]
        joined = "\n".join(draft_texts)
        self.assertIn("Contexte Canal Multi-Utilisateurs (Écho #0)", joined)
        self.assertIsInstance(out["metadata"].get("_echo_user_msg_updated_at"), int)
        self.assertGreater(out["metadata"]["_echo_user_msg_updated_at"], 0)


# ==============================================================================
# (d) Qdrant is_channel_memory (memory_and_rag_tool) & Purge SQLite (semantic_pruning)
# ==============================================================================
class TestQdrantAndSemanticPruning(_UsersRootMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._enter_temp_users_root()
        self.mem_mod = _load_module_from_path("memory_and_rag_tool_lot1_test", TOOLS_DIR / "memory_and_rag_tool.py")

    def test_memory_and_rag_tool_qdrant_isolation_filters(self) -> None:
        tools = self.mem_mod.Tools()
        captured_requests: List[Dict[str, Any]] = []

        class _FakeResp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                captured_requests.append({"method": "GET", "url": url})
                if url.endswith("/collections/echo_meta_artifacts"):
                    return _FakeResp(200, {"result": {}})
                return _FakeResp(404, {})

            async def put(self, url, json=None, **kwargs):
                captured_requests.append({"method": "PUT", "url": url, "json": json})
                return _FakeResp(200, {"status": "ok"})

            async def post(self, url, json=None, **kwargs):
                captured_requests.append({"method": "POST", "url": url, "json": json})
                return _FakeResp(200, {"result": []})

        chan_ctx_0 = {"role": "echo_0", "channel_id": "chan_qdrant_1", "master_uid": "u_1"}
        chan_ctx_p = {"role": "echo_partner", "channel_id": "chan_qdrant_1", "master_uid": "u_1", "owner_uid": "u_2", "partner_chat_id": "p_chat_2"}
        tag_chats_mock = mock.AsyncMock(return_value=[types.SimpleNamespace(id="priv_tagged_chat_1")])

        with (
            mock.patch.object(self.mem_mod, "get_internal_http_client", return_value=_FakeAsyncClient()),
            mock.patch.object(self.mem_mod.echo_rag, "generate_embedding", new=mock.AsyncMock(return_value=[0.1, 0.2, 0.3])),
            mock.patch.object(self.mem_mod.EchoCompactionEngine, "load_active_branch_ids", new=mock.AsyncMock(return_value=None)),
            mock.patch.object(self.mem_mod.Chats, "get_chat_list_by_user_id_and_tag_name", new=tag_chats_mock),
        ):
            # 1. Méta-Artéfacts strictement bloqués en contexte echo_0 (liste blanche stricte)
            res_upd_0 = asyncio.run(
                tools.update_meta_artifact(
                    fact="Redis utilise AOF en prod",
                    artifact_name="learning_hypotheses",
                    importance="4",
                    memory_id="learn_redis",
                    __user__={"id": "u_1"},
                    __metadata__={"chat_id": "chan_qdrant_1", "_echo_channel_ctx": chan_ctx_0},
                )
            )
            self.assertEqual(res_upd_0["status"]["status"], "error")
            self.assertEqual(res_upd_0["status"]["error_code"], "channel_forbidden")
            res_srch_0 = asyncio.run(
                tools.search_meta_artifacts(
                    query="Redis",
                    __user__={"id": "u_1"},
                    __metadata__={"chat_id": "chan_qdrant_1", "_echo_channel_ctx": chan_ctx_0},
                )
            )
            self.assertEqual(res_srch_0["status"]["status"], "error")
            self.assertEqual(res_srch_0["status"]["error_code"], "channel_forbidden")
            res_del_0 = asyncio.run(
                tools.delete_meta_artifact_item(
                    memory_id="learn_redis",
                    __user__={"id": "u_1"},
                    __metadata__={"chat_id": "chan_qdrant_1", "_echo_channel_ctx": chan_ctx_0},
                )
            )
            self.assertEqual(res_del_0["status"]["status"], "error")
            self.assertEqual(res_del_0["status"]["error_code"], "channel_forbidden")
            self.assertEqual(captured_requests, [])

            # 2. update_meta_artifact & search_meta_artifacts en chat privé -> aucun is_channel_memory ni must_not
            captured_requests.clear()
            asyncio.run(
                tools.update_meta_artifact(
                    fact="Préférence personnelle Redis",
                    artifact_name="alignment_profile",
                    importance="3",
                    memory_id="pref_redis",
                    __user__={"id": "u_2"},
                    __metadata__={"chat_id": "priv_chat_9"},
                )
            )
            put_reqs = [r for r in captured_requests if r["method"] == "PUT" and r["url"].endswith("/points")]
            self.assertEqual(len(put_reqs), 1)
            pt = put_reqs[0]["json"]["points"][0]
            self.assertEqual(pt["id"], str(uuid.uuid5(uuid.NAMESPACE_DNS, "u_2_pref_redis")))
            self.assertNotIn("is_channel_memory", pt["payload"])
            self.assertEqual(pt["payload"].get("chat_id"), "priv_chat_9")

            captured_requests.clear()
            asyncio.run(
                tools.search_meta_artifacts(
                    query="préférences",
                    __user__={"id": "u_2"},
                    __metadata__={"chat_id": "priv_chat_9"},
                )
            )
            search_priv = [r for r in captured_requests if r["method"] == "POST" and r["url"].endswith("/points/search")][0]["json"]["filter"]
            self.assertEqual(search_priv, {"must": [{"key": "user_id", "match": {"value": "u_2"}}]})
            self.assertNotIn("must_not", search_priv)

            # 3. search_meta_artifacts sous echo_partner -> lecture seule sur owner_uid sans is_channel_memory
            captured_requests.clear()
            asyncio.run(
                tools.search_meta_artifacts(
                    query="préférences",
                    __user__={"id": "u_2"},
                    __metadata__={"chat_id": "p_chat_2", "_echo_channel_ctx": chan_ctx_p},
                )
            )
            search_p = [r for r in captured_requests if r["method"] == "POST" and r["url"].endswith("/points/search")][0]["json"]["filter"]
            self.assertEqual(search_p, {"must": [{"key": "user_id", "match": {"value": "u_2"}}]})
            self.assertNotIn("must_not", search_p)

            # 4. search_sessions_context sous echo_0 -> restreint au chat_id du canal (et tag bloqué)
            captured_requests.clear()
            res_sess = asyncio.run(
                tools.search_sessions_context(
                    mode="semantic",
                    query="Redis",
                    global_search=False,
                    __user__={"id": "u_1"},
                    __metadata__={"chat_id": "chan_qdrant_1", "_echo_channel_ctx": chan_ctx_0},
                )
            )
            self.assertEqual(res_sess["status"]["status"], "success")
            sess_post = [r for r in captured_requests if r["method"] == "POST" and "/points/search" in r["url"]][0]["json"]
            self.assertIn({"key": "user_id", "match": {"value": "u_1"}}, sess_post["filter"]["must"])
            self.assertIn({"key": "chat_id", "match": {"value": "chan_qdrant_1"}}, sess_post["filter"]["must"])

            res_sess_tag_0 = asyncio.run(
                tools.search_sessions_context(
                    mode="semantic",
                    query="Redis",
                    tag="perso",
                    __user__={"id": "u_1"},
                    __metadata__={"chat_id": "chan_qdrant_1", "_echo_channel_ctx": chan_ctx_0},
                )
            )
            self.assertEqual(res_sess_tag_0["status"]["status"], "error")
            self.assertEqual(res_sess_tag_0["status"]["error_code"], "channel_forbidden")

            # 5. search_sessions_context sous echo_partner — double périmètre lecture seule :
            # (a) global_search=False sans tag -> RAG local du canal (master_uid, channel_id)
            captured_requests.clear()
            res_p_local = asyncio.run(
                tools.search_sessions_context(
                    mode="semantic",
                    query="Redis",
                    global_search=False,
                    __user__={"id": "u_2"},
                    __metadata__={"chat_id": "p_chat_2", "_echo_channel_ctx": chan_ctx_p},
                )
            )
            self.assertEqual(res_p_local["status"]["status"], "success")
            p_local_must = [r for r in captured_requests if r["method"] == "POST" and "/points/search" in r["url"]][0]["json"]["filter"]["must"]
            self.assertIn({"key": "user_id", "match": {"value": "u_1"}}, p_local_must)
            self.assertIn({"key": "chat_id", "match": {"value": "chan_qdrant_1"}}, p_local_must)

            # (b) global_search=True -> RAG inter-sessions personnel (owner_uid)
            captured_requests.clear()
            res_p_glob = asyncio.run(
                tools.search_sessions_context(
                    mode="semantic",
                    query="Redis",
                    global_search=True,
                    __user__={"id": "u_2"},
                    __metadata__={"chat_id": "p_chat_2", "_echo_channel_ctx": chan_ctx_p},
                )
            )
            self.assertEqual(res_p_glob["status"]["status"], "success")
            p_glob_must = [r for r in captured_requests if r["method"] == "POST" and "/points/search" in r["url"]][0]["json"]["filter"]["must"]
            self.assertIn({"key": "user_id", "match": {"value": "u_2"}}, p_glob_must)
            self.assertFalse(any(f.get("key") == "chat_id" for f in p_glob_must))

            # (c) tag -> résolution sur owner_uid et filtrage Qdrant sur owner_uid + chat_ids taggés
            captured_requests.clear()
            tag_chats_mock.reset_mock()
            res_p_tag = asyncio.run(
                tools.search_sessions_context(
                    mode="semantic",
                    query="Redis",
                    global_search=False,
                    tag="projet_perso",
                    __user__={"id": "u_2"},
                    __metadata__={"chat_id": "p_chat_2", "_echo_channel_ctx": chan_ctx_p},
                )
            )
            self.assertEqual(res_p_tag["status"]["status"], "success")
            tag_chats_mock.assert_awaited_once_with(user_id="u_2", tag_name="projet_perso", skip=0, limit=100)
            p_tag_must = [r for r in captured_requests if r["method"] == "POST" and "/points/search" in r["url"]][0]["json"]["filter"]["must"]
            self.assertIn({"key": "user_id", "match": {"value": "u_2"}}, p_tag_must)
            self.assertIn({"key": "chat_id", "match": {"any": ["priv_tagged_chat_1"]}}, p_tag_must)

    def test_semantic_pruning_purges_orphan_channel_partners_under_both_configs(self) -> None:
        if str(ADMIN_DIR) not in sys.path:
            sys.path.insert(0, str(ADMIN_DIR))
        pruning_mod = _load_module_from_path("semantic_pruning_lot1_test", ADMIN_DIR / "services" / "semantic_pruning.py")

        admin_email = pruning_mod.SYSTEM_ADMIN_EMAIL

        def _create_webui_db(db_path: str) -> None:
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE user (id TEXT PRIMARY KEY, email TEXT);
                    CREATE TABLE auth (id TEXT PRIMARY KEY);
                    CREATE TABLE access_grant (id TEXT PRIMARY KEY, principal_type TEXT, principal_id TEXT);
                    CREATE TABLE file (id TEXT PRIMARY KEY, user_id TEXT, path TEXT);
                    CREATE TABLE chat (id TEXT PRIMARY KEY, user_id TEXT, meta TEXT);
                    """
                )
                conn.execute("INSERT INTO user (id, email) VALUES ('u_admin', ?)", (admin_email,))
                conn.execute("INSERT INTO user (id, email) VALUES ('u_1', 'u1@example.com')")
                conn.execute("INSERT INTO auth (id) VALUES ('u_admin'), ('u_1')")
                # 1. Canal actif + partenaire rattaché actif
                conn.execute("INSERT INTO chat (id, user_id, meta) VALUES ('c_chan_alive', 'u_1', ?)", (json.dumps({"is_channel": True}),))
                conn.execute(
                    "INSERT INTO chat (id, user_id, meta) VALUES ('c_partner_alive', 'u_1', ?)",
                    (json.dumps({"is_channel_partner": True, "channel_id": "c_chan_alive"}),),
                )
                # 2. Partenaire orphelin (channel_id inexistant)
                conn.execute(
                    "INSERT INTO chat (id, user_id, meta) VALUES ('c_partner_orphan_missing', 'u_1', ?)",
                    (json.dumps({"is_channel_partner": True, "channel_id": "c_deleted"}),),
                )
                # 3. Partenaire orphelin (channel_id NULL)
                conn.execute(
                    "INSERT INTO chat (id, user_id, meta) VALUES ('c_partner_orphan_null', 'u_1', ?)",
                    (json.dumps({"is_channel_partner": True}),),
                )
                # 4. Chat privé normal + chat d'un utilisateur inexistant
                conn.execute("INSERT INTO chat (id, user_id, meta) VALUES ('c_private', 'u_1', '{}')")
                conn.execute("INSERT INTO chat (id, user_id, meta) VALUES ('c_orphan_user', 'u_deleted', '{}')")
                conn.commit()

        class _FakeSyncResp:
            def __init__(self, status_code: int, data: dict):
                self.status_code = status_code
                self._data = data
                self.text = json.dumps(data)

            def json(self):
                return self._data

        def _fake_http_get(url, **kwargs):
            if "/api/v1/users/" in url:
                return _FakeSyncResp(200, {"users": []})
            return _FakeSyncResp(200, {"status": "ok"})

        def _fake_http_post(url, **kwargs):
            if "/api/v1/auths/signin" in url:
                return _FakeSyncResp(200, {"token": "jwt_ok"})
            return _FakeSyncResp(200, {"status": "ok", "result": {"points": []}})

        for purge_users, purge_chats in ((True, True), (False, False)):
            with self.subTest(purge_orphaned_users=purge_users, purge_orphaned_chats=purge_chats):
                with tempfile.TemporaryDirectory() as td:
                    db_path = os.path.join(td, "webui.db")
                    users_root = os.path.join(td, "users")
                    os.makedirs(users_root, exist_ok=True)
                    _create_webui_db(db_path)

                    cfg = {
                        "purge_orphaned_users": purge_users,
                        "purge_orphaned_chats": purge_chats,
                        "purge_dead_branches": False,
                        "memory_ttl": {"lvl1": 30, "lvl2": 60, "lvl3": 180, "lvl4": 365, "lvl5": 540},
                    }

                    with (
                        mock.patch.object(pruning_mod, "WEBUI_DB_PATH", db_path),
                        mock.patch.object(pruning_mod, "OWUI_DB_PATH", db_path),
                        mock.patch.object(pruning_mod, "ECHO_USERS_ROOT", users_root),
                        mock.patch.object(pruning_mod, "UPLOADS_DIR", os.path.join(td, "uploads")),
                        mock.patch.object(pruning_mod, "TMP_UPLOADS_DIR", os.path.join(td, "tmp_uploads")),
                        mock.patch.object(pruning_mod, "DOWNLOADS_DIR", os.path.join(td, "downloads")),
                        mock.patch.object(pruning_mod, "MCP_CACHE_DIR", os.path.join(td, "mcp_cache")),
                        mock.patch.object(pruning_mod, "N8N_DB_PATH", os.path.join(td, "n8n.sqlite")),
                        mock.patch.object(pruning_mod, "load_maint_config", return_value=cfg),
                        mock.patch.object(pruning_mod, "save_maint_config"),
                        mock.patch.object(pruning_mod, "save_maint_report"),
                        mock.patch.object(pruning_mod, "get_instance_secret", return_value="secret_pwd"),
                        mock.patch.object(pruning_mod, "consolidate_memories_for_user", return_value={"points_promoted": 0}),
                        mock.patch.object(pruning_mod.httpx, "get", side_effect=_fake_http_get),
                        mock.patch.object(pruning_mod.httpx, "post", side_effect=_fake_http_post),
                    ):
                        _, stats = pruning_mod._run_semantic_pruning(silent=True)

                    conn = sqlite3.connect(db_path)
                    remaining_ids = {r[0] for r in conn.execute("SELECT id FROM chat").fetchall()}
                    conn.close()

                    self.assertNotIn("c_partner_orphan_missing", remaining_ids)
                    self.assertNotIn("c_partner_orphan_null", remaining_ids)
                    self.assertIn("c_chan_alive", remaining_ids)
                    self.assertIn("c_partner_alive", remaining_ids)
                    self.assertIn("c_private", remaining_ids)
                    if purge_users or purge_chats:
                        self.assertNotIn("c_orphan_user", remaining_ids)
                        self.assertGreaterEqual(stats["sqlite_ghosts"], 3)
                    else:
                        self.assertIn("c_orphan_user", remaining_ids)
                        self.assertEqual(stats["sqlite_ghosts"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
