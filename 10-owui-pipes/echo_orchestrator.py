# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Écho
author: Wilfried BARNAVON
version: 6.65.3.1
requirements: asyncssh
description: ECHO - Orchestrateur
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.3.1: Fast-Track agnostique sans normalize_response_schema prématuré, garde Auto-Continue/boost en canal, élagage pré-refus canal et publication turn_status.
# 6.64.1.1: Garde HUD _get_ui_display model_selection_mode == 'static' et affichage thinking 'auto' si default_level vide.
# 6.64.0.1: Garde Auto-Continue limitée à max_output_tokens=0 (Auto) et diagnostic troncature <thought>/toolCallTruncated.
# 6.62.4.2: Panthéon v2 utilisateur (has_user_pantheon), sonde initiale résiliente, _is_model_available + garde adapt_cognition, current_engine dynamique intra-tour, _get_ui_display protégé.
# 6.62.3.1: Pré-contrôle has_active_credentials() via logical_model_key="MODEL_APOLLO" pour vérifier _admin en mode forced global.


# ==============================================================================
# SECTION 0 : IMPORTS & CONFIGURATION
# ==============================================================================
import sys
import inspect
import secrets
import re
import time
import json
import orjson
from datetime import datetime, timedelta
from typing import List, Dict, Optional, AsyncGenerator, Literal, Any, Union

# Importations ECHO Strictes (Volume Docker)
sys.path.append("/app/backend/echo_libs")

# --- IMPORTATIONS ECHO STRICTES (Consolidées) ---
from echo_events import EchoEvents
import echo_i18n
from echo_state_manager import EchoStateManager
from echo_core import (
    split_thought_process,
    estimate_token_size,
    smart_truncate_history,
    compute_context_thresholds,
    build_model_identity,
    resolve_placeholders,
    ensure_gemini_parts,
    unbox_tool_output,
    wrap_tool_output,
    convert_owui_tools,
    load_assembled_system_prompt,
    EchoCompactionEngine,
    parse_active_tool_packs,
    filter_tools_by_active_packs,
    build_adapt_cognition_decl,
)
from echo_gemini_client import EchoGeminiClient, describe_empty_llm_response
from echo_http import FatalAPIError
from echo_logger import DebugLogger
from echo_constants import (
    MODEL_ZEPHYR,
    get_allowed_models, parse_model_policy,
    FILE_INGESTION_STATUS,
    ECHO_MAX_CONTEXT_SIZE,
    ECHO_MODELS_REGISTRY, get_model_identity, get_generation_config,
    get_descending_cascade, ECHO_ENDPOINT_LOCK_TIMEOUT_MIN,
    ECHO_THINKING_LIGHT_TASK,
    ECHO_THINKING_POLICY_DEFAULT, ECHO_THINKING_POLICY_LITERAL,
    can_auto_boost_thinking,
    AEC_REMINDERS,
    ECHO_TURN_CONTEXT,
    ECHO_CHANNEL_THINKING_LEVEL, ECHO_CHANNEL_MAX_OUTPUT_TOKENS,
    ECHO_COGNITIVE_TOOL_NAME,
    ECHO_LOWEST_TIER_ALLOWED_TOOLS,
    ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY,
)
from echo_paths import resolve_upload_file_path
from echo_protocol import FAST_TRACK_TASK_SCHEMAS
from echo_subagent_hub import _TOOLS_CACHE, register_chat_tools  # noqa: E402
from echo_channels import (
    ECHO_CHANNEL_CONTEXT,
    resolve_active_channel_context,
    filter_tools_for_channel,
)
from engines import EchoEngineRouter, get_engine, load_admin_models_config
from engines.helpers import is_admin_pantheon_explicit
from engines.specs import ContextWindowExceededError, EngineRoleUnavailableError, LANE_BACKGROUND, LANE_INTERACTIVE


# --- IMPORTATIONS TIERCES CRITIQUES ---
try:
    import httpx  # noqa: F401
    from pydantic import BaseModel, ConfigDict, Field, model_validator
    # Protocole HTTP/2 obligatoire (h2)
    import h2  # noqa: F401
    import logging
    log = logging.getLogger("echo.echo_orchestrator")
except ImportError as e:
    missing_module = e.name or "inconnu"
    raise ImportError(f"❌ Module critique manquant : '{missing_module}'. ECHO exige httpx, orjson, pybase64 et h2 (HTTP/2).") from e

_ORIG_GEMINI_STREAM = EchoGeminiClient.stream

# ==============================================================================
# SECTION 4 : USER DATA MANAGER (PROXY)
# ==============================================================================
class UserDataManager:
    def __init__(self, user_id: str = "system", chat_id: Optional[str] = None, debug_mode: bool = False):
        self.state_manager = EchoStateManager(user_id=user_id, chat_id=chat_id)
        self.identity_manager = EchoStateManager(user_id=user_id, chat_id=None)
        self.debug_mode = debug_mode

    @staticmethod
    def _sanitize_shadow_none_parts(shadow: Optional[List[dict]]) -> Optional[List[dict]]:
        """Purge auto-cicatrisante des parts parasites {'text': 'None'} scellées devant un functionCall."""
        if not isinstance(shadow, list):
            return shadow
        for item in shadow:
            if isinstance(item, dict) and item.get("role") in ("model", "assistant") and isinstance(item.get("parts"), list):
                parts = item["parts"]
                if any(isinstance(p, dict) and "functionCall" in p for p in parts):
                    item["parts"] = [
                        p for p in parts
                        if not (isinstance(p, dict) and "text" in p and "functionCall" not in p and str(p.get("text") or "").strip() == "None")
                    ]
        return shadow

    def get_shadow(self, message_id: str, updated_at: Optional[int] = None) -> Optional[List[dict]]:
        """Restauration Bit-Perfect par ID physique (et Timestamp optionnel pour user)."""
        return self._sanitize_shadow_none_parts(self.state_manager.get_shadow(message_id, updated_at))

    def save_shadow(
        self,
        message_id: str,
        updated_at: Optional[int],
        parts: List[dict],
        chat_id: str,
        role: str,
        model_id: Optional[str] = None,
        parent_id: Optional[str] = None,
    ):
        """Scellement définitif de l'ombre d'un message."""
        self.state_manager.save_message_shadow(
            message_id,
            chat_id,
            role,
            parts,
            updated_at,
            model_id=model_id,
            parent_id=parent_id,
        )

    def sync_shadow_parent_ids(self, parent_map: Dict[str, Optional[str]]) -> int:
        return self.state_manager.sync_shadow_parent_ids(parent_map)

    def get_shadow_branch_lineage(self, leaf_message_id: str) -> List[Dict[str, Any]]:
        lineage = self.state_manager.get_shadow_branch_lineage(leaf_message_id)
        for node in lineage:
            if isinstance(node, dict) and node.get("role") in ("assistant", "model"):
                node["parts"] = self._sanitize_shadow_none_parts(node.get("parts")) or []
        return lineage

    def get_turn_continuity_state(self, message_id: str) -> Dict[str, Any]:
        return self.state_manager.get_turn_continuity_state(message_id)

    def get_tool_call(self, call_id: str) -> Optional[Dict[str, Any]]:
        return self.state_manager.get_tool_call(call_id)

    def get_last_active_model(self) -> Optional[str]:
        return self.state_manager.get_last_active_model()

    def save_tool_call(
        self,
        call_id: str,
        func_name: str,
        args: Any,
        message_id: Optional[str] = None,
        continuity_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.state_manager.save_tool_call(
            call_id, func_name, args, message_id=message_id, continuity_state=continuity_state
        )

    def save_session_setting(self, key: str, value: str):
        self.state_manager.save_session_setting(key, value)

    def get_session_setting(self, key: str) -> Optional[str]:
        return self.state_manager.get_session_setting(key)

    def save_context_stats(self, stats: dict):
        self.state_manager.save_context_stats(stats)

    def get_last_context_stats(self) -> dict:
        return self.state_manager.get_last_context_stats()

# ==============================================================================
# SECTION 5 : ORCHESTRATEUR (SUTURE & PROTOCOLE)
# ==============================================================================
class Orchestrator:
    def __init__(self, valves, user_valves, data_dir: str, user_id: str, chat_id: str = None, model_origin: str = "unknown"):
        self.valves = valves; self.user_valves = user_valves
        self.user_id = user_id
        self.user_data_manager = UserDataManager(user_id, chat_id, valves.DEBUG_MODE)
        self.tool_map = {}; self.logger = DebugLogger(data_dir, chat_id) if valves.DEBUG_MODE else None
        self.model_origin = model_origin

    def _mutate_context_identity(self, context: List[Dict], new_model: str, old_model: str):
        """
        Mutation chirurgicale de l'AEC XML dans le contexte (<artifact id="AEC_modele">).
        Patche exclusivement la dernière occurrence (tour courant) afin de préserver
        le cache des préfixes de l'API Gemini sur les tours historiques.
        Met à jour self.model_origin pour les prochains resolve_placeholders.
        """
        new_identity = build_model_identity(new_model)
        old_identity = build_model_identity(old_model)

        found = False
        for msg in reversed(context):
            for part in msg.get("parts", []):
                if "text" in part and '<artifact id="AEC_modele">' in part["text"]:
                    part["text"] = re.sub(
                        r'(<modele_actuel>)(.*?)(</modele_actuel>)',
                        rf'\g<1>{new_identity}\g<3>',
                        part["text"]
                    )
                    part["text"] = re.sub(
                        r'(<modele_origine>)(.*?)(</modele_origine>)',
                        rf'\g<1>{old_identity}\g<3>',
                        part["text"]
                    )
                    found = True
                    break
            if found:
                break

        self.model_origin = old_model

    def _sync_user_shadow_in_place(
        self,
        msg: Dict[str, Any],
        u_parts: List[Dict[str, Any]],
        chat_id: str,
        model_id: str,
        parent_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Synchronise chirurgicalement en base une édition in-place UI sur une ombre user existante."""
        msg_id = msg.get("id")
        updated_at = msg.get("updated_at")
        raw_c = msg.get("content") or ""
        if isinstance(raw_c, list):
            curr_txt = "".join(
                str(it.get("text", ""))
                for it in raw_c
                if isinstance(it, dict) and it.get("type") == "text"
            )
        else:
            curr_txt = str(raw_c or "")
        curr_txt = re.sub(
            r'^\s*<artifact\s+id="AEC_evenement_systeme">.*?</artifact>\s*',
            "",
            curr_txt,
            flags=re.DOTALL,
        )
        m_req = re.search(r"<REQUETE_UTILISATEUR>(.*?)</REQUETE_UTILISATEUR>", curr_txt, flags=re.DOTALL)
        if m_req:
            curr_txt = m_req.group(1)
        resolved_curr = resolve_placeholders(curr_txt, model_id, self.model_origin).strip()
        _channel_prefixes = ("[Locuteur :", "[Intervention publique — Écho #")
        if resolved_curr:
            sh_mod = False
            for p in u_parts:
                if isinstance(p, dict) and "text" in p and "<REQUETE_UTILISATEUR>" in p["text"]:
                    m_sh = re.search(
                        r"<REQUETE_UTILISATEUR>(.*?)</REQUETE_UTILISATEUR>",
                        p["text"],
                        flags=re.DOTALL,
                    )
                    if m_sh:
                        m_sh_inner = m_sh.group(1).strip()
                        if m_sh_inner.startswith(_channel_prefixes) and not resolved_curr.startswith(_channel_prefixes):
                            header, _, shadow_body = m_sh_inner.partition("\n")
                            if shadow_body.strip() == resolved_curr:
                                continue
                            new_inner = f"{header.strip()}\n{resolved_curr}"
                        elif m_sh_inner != resolved_curr:
                            new_inner = resolved_curr
                        else:
                            continue
                        p["text"] = re.sub(
                            r"<REQUETE_UTILISATEUR>.*?</REQUETE_UTILISATEUR>",
                            lambda _: f"<REQUETE_UTILISATEUR>\n{new_inner}\n</REQUETE_UTILISATEUR>",
                            p["text"],
                            flags=re.DOTALL,
                        )
                        sh_mod = True
                        break
            if sh_mod and msg_id:
                self.user_data_manager.save_shadow(
                    msg_id,
                    updated_at or int(time.time()),
                    u_parts,
                    chat_id,
                    "user",
                    parent_id=parent_id,
                )
        return u_parts

    def _sync_assistant_shadow_in_place(
        self,
        last_owui_asst: Optional[Dict[str, Any]],
        existing_asst_sh: List[Dict[str, Any]],
        turn_asst_id: Optional[str],
        turn_asst_ts: Optional[int],
        chat_id: str,
        model_id: str,
        parent_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Synchronise chirurgicalement en base une édition in-place UI sur le texte final d'une ombre assistant."""
        if not last_owui_asst:
            return existing_asst_sh
        c_raw = last_owui_asst.get("content") or ""
        c_clean, _ = split_thought_process(c_raw if isinstance(c_raw, str) else str(c_raw or ""))
        owui_clean = resolve_placeholders(c_clean, model_id, self.model_origin).strip()
        last_sh_model = next(
            (m for m in reversed(existing_asst_sh) if isinstance(m, dict) and m.get("role") == "model"),
            None,
        )
        if last_sh_model and owui_clean:
            sh_parts = last_sh_model.get("parts", [])
            sh_text = "".join(
                str(p.get("text", "")) for p in sh_parts if isinstance(p, dict) and "text" in p
            ).strip()
            if sh_text != owui_clean:
                try:
                    active_engine, _, _ = EchoEngineRouter().resolve_binding(
                        self.user_id, self.model_origin or MODEL_ZEPHYR, chat_id=chat_id
                    )
                except Exception:
                    active_engine = get_engine("gemini-codeassist")
                prev_cont = active_engine.extract_stream_turn_continuity(sh_parts)
                fc_parts = [p for p in sh_parts if isinstance(p, dict) and "functionCall" in p]
                new_text_parts = ensure_gemini_parts(owui_clean, model_id, self.model_origin)
                updated_parts = new_text_parts + fc_parts
                updated_parts = active_engine.hydrate_turn_continuity(updated_parts, prev_cont)
                last_sh_model["parts"] = ensure_gemini_parts(updated_parts, model_id, self.model_origin)
                if turn_asst_id:
                    self.user_data_manager.save_shadow(
                        turn_asst_id,
                        turn_asst_ts or int(time.time()),
                        existing_asst_sh,
                        chat_id,
                        "assistant",
                        parent_id=parent_id,
                    )
        return existing_asst_sh

    async def prepare_context(
        self,
        body: Dict,
        chat_id: str,
        target_model: str,
        __metadata__: Optional[Dict] = None,
        events: Optional[EchoEvents] = None,
        lang: Optional[str] = None,
        overhead_tokens: Optional[int] = None,
    ) -> List[Dict]:
        """RESTAURATION Bit-Perfect avec Contrôle Temporel Strict (Anti-Ghosting)."""
        messages = body.get("messages", [])
        meta = {**(__metadata__ or {}), **body.get("metadata", {})}
        model_id = target_model
        eff_lang = lang or echo_i18n.resolve_backend_lang(
            user_id=getattr(self.user_data_manager.state_manager, "user_id", None),
            meta_vars=meta.get("variables") if isinstance(meta, dict) else None,
        )

        branch_messages = None
        if chat_id and messages:
            try:
                branch_messages = await EchoCompactionEngine.load_active_branch_messages(chat_id)
                if branch_messages:
                    EchoCompactionEngine.rehydrate_messages_metadata(messages, branch_messages)
            except Exception as e:
                log.warning(f"[PipeEngine] Réhydratation branch_messages ignorée: {e}")

        # Nettoyage des AEC orphelins postérieurs au dernier tour reçu (gestion des retouches de messages)
        if messages:
            t_pivot = max([m.get("updated_at") or 0 for m in messages] + [0])
            if t_pivot > 0:
                from echo_aec import EchoAEC
                EchoAEC.purge_orphaned_events(self.user_data_manager.state_manager, t_pivot)

        # --- [NOUVEAU] Rappels Cognitifs Multi-Axes par Charge (Tokens Exacts) ---
        # Évaluation avant la boucle pour intégration native dans la Suture Bit-Perfect.
        last_stats = self.user_data_manager.get_last_context_stats()
        raw_ov = (
            overhead_tokens
            if overhead_tokens is not None
            else (last_stats.get("overhead_tokens") if isinstance(last_stats, dict) else 0)
        )
        eff_overhead = (
            raw_ov
            if (isinstance(raw_ov, int) and not isinstance(raw_ov, bool) and raw_ov >= 0)
            else 0
        )
        if last_stats and messages and messages[-1].get("role") == "user":
            current_tokens = last_stats.get("promptTokenCount", 0)
            sys_events_to_inject = []

            effective_max_ctx = ECHO_MAX_CONTEXT_SIZE
            try:
                max_in, _ = EchoEngineRouter().get_context_limits(
                    self.user_id, target_model or self.model_origin or MODEL_ZEPHYR, chat_id=chat_id
                )
                if isinstance(max_in, int) and max_in > 0:
                    effective_max_ctx = max_in
            except Exception:
                pass

            if eff_overhead > 0:
                _rem_usable: Optional[int] = compute_context_thresholds(
                    effective_max_ctx, eff_overhead
                )["usable_budget"]
                _rem_conv_tokens = max(0, current_tokens - eff_overhead)
            else:
                _rem_usable = None
                _rem_conv_tokens = current_tokens

            if _rem_usable is None or _rem_usable >= 8192:
                from echo_aec import EchoAEC
                for reminder in AEC_REMINDERS:
                    pct = reminder.get("context_pct")
                    if isinstance(pct, (int, float)) and pct > 0:
                        threshold = (
                            int(_rem_usable * pct)
                            if _rem_usable is not None
                            else int(effective_max_ctx * pct)
                        )
                    else:
                        threshold = reminder.get("token_threshold", 0)
                    if threshold > 0:
                        current_tier = _rem_conv_tokens // threshold
                        if current_tier > 0:
                            setting_key = f"aec_tier_{reminder['id']}"
                            last_tier_str = self.user_data_manager.get_session_setting(setting_key)
                            last_tier = int(last_tier_str) if last_tier_str else 0

                            if current_tier > last_tier:
                                event_id = EchoAEC.record_event(
                                    state_manager=self.user_data_manager.state_manager,
                                    event_name=reminder["id"],
                                    status="active",
                                    summary=reminder["message"],
                                    resource_type="aec_directive"
                                )
                                sys_events_to_inject.append({
                                    "id": event_id,
                                    "type": "rappel_cognitif",
                                    "message": reminder["message"],
                                    "tier": current_tier
                                })
                                self.user_data_manager.save_session_setting(setting_key, str(current_tier))

                                if events:
                                    await events.status(
                                        echo_i18n.t(
                                            "echo.pipe.model_alignment_status",
                                            eff_lang,
                                            reminder_id=reminder["id"],
                                        ),
                                        done=True,
                                    )

            if sys_events_to_inject:
                aec_text = EchoAEC.render_system_events(sys_events=sys_events_to_inject)
                last_content = messages[-1].get("content")
                if isinstance(last_content, list):
                    messages[-1]["content"] = [{"type": "text", "text": aec_text}] + list(last_content)
                else:
                    messages[-1]["content"] = aec_text + str(last_content or "")

        # --- RÉSOLUTION DU CHECKPOINT DE COMPACTION CONTEXTUELLE IN-PLACE ---
        ckpt_prefix = []
        cut_msg_idx = 0
        raw_ckpt = self.user_data_manager.get_session_setting("context_checkpoint")
        if raw_ckpt:
            try:
                ckpt_data = orjson.loads(raw_ckpt)
                if branch_messages is None:
                    branch_messages = await EchoCompactionEngine.load_active_branch_messages(
                        chat_id
                    )
                ckpt_prefix, cut_msg_idx = EchoCompactionEngine.resolve_active_window(
                    messages, ckpt_data, branch_messages
                )
            except Exception as e:
                log.warning(f"[PipeEngine] Lecture context_checkpoint ignorée: {e}")

        final_contents = list(ckpt_prefix)
        body["_echo_ckpt_prefix_len"] = len(ckpt_prefix)
        pending_asst_shadows: List[tuple] = []
        all_turns = EchoCompactionEngine.split_into_turns(messages)
        active_turns = EchoCompactionEngine.split_into_turns(messages[cut_msg_idx:])

        # Construction de la carte causale parent_id sur l'arbre actif (branch_messages + messages)
        branch_parent_map: Dict[str, Optional[str]] = {}
        if branch_messages:
            prev_bm_id: Optional[str] = None
            for bm in branch_messages:
                if isinstance(bm, dict) and bm.get("id"):
                    bm_id = str(bm["id"])
                    raw_pid = bm.get("parentId") or bm.get("parent_id") or prev_bm_id
                    branch_parent_map[bm_id] = str(raw_pid) if raw_pid else None
                    prev_bm_id = bm_id

        prev_chain_id: Optional[str] = None
        for t_all in all_turns:
            for um in [m for m in t_all["messages"] if EchoCompactionEngine.is_real_user_turn(m)]:
                um_id = um.get("id")
                if not um_id and um is (messages[-1] if messages else None):
                    um_id = meta.get("_echo_user_msg_id") or meta.get("user_message_id")
                    if um_id:
                        um["id"] = um_id
                if um_id:
                    s_uid = str(um_id)
                    explicit_pid = (
                        um.get("parentId")
                        or um.get("parent_id")
                        or (meta.get("_echo_user_msg_parent_id") if um is (messages[-1] if messages else None) else None)
                    )
                    resolved_pid = prev_chain_id or branch_parent_map.get(s_uid) or (str(explicit_pid) if explicit_pid else None)
                    branch_parent_map[s_uid] = resolved_pid
                    prev_chain_id = s_uid
            non_u_all = [
                m for m in t_all["messages"]
                if not EchoCompactionEngine.is_real_user_turn(m) and m.get("role") != "system"
            ]
            if non_u_all:
                asst_id_all = next(
                    (m.get("_echo_turn_asst_id") or m.get("id") for m in reversed(non_u_all) if m.get("_echo_turn_asst_id") or m.get("id")),
                    None,
                )
                if asst_id_all:
                    s_aid = str(asst_id_all)
                    resolved_apid = prev_chain_id or branch_parent_map.get(s_aid)
                    branch_parent_map[s_aid] = resolved_apid
                    prev_chain_id = s_aid

        if chat_id and branch_parent_map:
            self.user_data_manager.sync_shadow_parent_ids(branch_parent_map)

        # --- LECTURE ARBORESCENTE DIRECTE DEPUIS SESSION.DB (CURSEUR 4B) ---
        # Pour tous les tours passés achevés (past_turns), on remonte directement la lignée SQLite
        # via get_shadow_branch_lineage sans retraduire l'historique OpenAI.
        start_turn_idx = 0
        if chat_id and len(active_turns) > 1:
            past_turns = active_turns[:-1]
            expected_past_nodes: List[Dict[str, Any]] = []
            can_use_direct_lineage = True
            for pt in past_turns:
                pt_u_msgs = [m for m in pt["messages"] if EchoCompactionEngine.is_real_user_turn(m)]
                for um in pt_u_msgs:
                    uid = um.get("id")
                    if not uid:
                        can_use_direct_lineage = False
                        break
                    expected_past_nodes.append({"id": str(uid), "role": "user", "msg": um})
                if not can_use_direct_lineage:
                    break
                pt_non_u = [
                    m for m in pt["messages"]
                    if not EchoCompactionEngine.is_real_user_turn(m) and m.get("role") != "system"
                ]
                if pt_non_u:
                    aid = next(
                        (m.get("_echo_turn_asst_id") or m.get("id") for m in reversed(pt_non_u) if m.get("_echo_turn_asst_id") or m.get("id")),
                        None,
                    )
                    last_asst_m = next(
                        (m for m in reversed(pt_non_u) if m.get("role") in ("assistant", "model")),
                        None,
                    )
                    ats = next(
                        (m.get("_echo_turn_asst_ts") or m.get("updated_at") for m in reversed(pt_non_u) if m.get("_echo_turn_asst_ts") or m.get("updated_at")),
                        None,
                    )
                    if not aid:
                        can_use_direct_lineage = False
                        break
                    expected_past_nodes.append({
                        "id": str(aid),
                        "role": "assistant",
                        "msg": last_asst_m,
                        "ts": ats,
                    })

            if can_use_direct_lineage and expected_past_nodes:
                leaf_past_id = expected_past_nodes[-1]["id"]
                first_past_id = expected_past_nodes[0]["id"]
                raw_lineage = self.user_data_manager.get_shadow_branch_lineage(leaf_past_id)
                win_start_idx = next(
                    (i for i, n in enumerate(raw_lineage) if n.get("message_id") == first_past_id),
                    -1,
                )
                if win_start_idx >= 0:
                    lineage_win = raw_lineage[win_start_idx:]
                    expected_ids = [n["id"] for n in expected_past_nodes]
                    lineage_ids = [n.get("message_id") for n in lineage_win]
                    if lineage_ids == expected_ids:
                        all_asst_valid = all(
                            isinstance(l_node.get("parts"), list)
                            and len(l_node["parts"]) > 0
                            and isinstance(l_node["parts"][0], dict)
                            and "role" in l_node["parts"][0]
                            for l_node, e_node in zip(lineage_win, expected_past_nodes)
                            if e_node["role"] == "assistant"
                        )
                        if all_asst_valid:
                            for l_node, e_node in zip(lineage_win, expected_past_nodes):
                                n_mid = e_node["id"]
                                n_pid = branch_parent_map.get(n_mid)
                                if e_node["role"] == "user":
                                    u_parts = self._sync_user_shadow_in_place(
                                        e_node["msg"],
                                        list(l_node.get("parts") or []),
                                        chat_id,
                                        model_id,
                                        parent_id=n_pid,
                                    )
                                    if len(final_contents) > len(ckpt_prefix) and final_contents[-1].get("role") == "user":
                                        final_contents[-1]["parts"] = EchoCompactionEngine.merge_consecutive_user_parts(
                                            final_contents[-1]["parts"], u_parts
                                        )
                                    else:
                                        final_contents.append({"role": "user", "parts": u_parts})
                                else:
                                    asst_sh = self._sync_assistant_shadow_in_place(
                                        e_node["msg"],
                                        list(l_node.get("parts") or []),
                                        n_mid,
                                        e_node.get("ts"),
                                        chat_id,
                                        model_id,
                                        parent_id=n_pid,
                                    )
                                    final_contents.extend(asst_sh)
                            start_turn_idx = len(past_turns)

        for t_idx in range(start_turn_idx, len(active_turns)):
            turn = active_turns[t_idx]
            is_in_flight_tool_turn = (
                t_idx == len(active_turns) - 1
                and bool(messages)
                and messages[-1].get("role") == "tool"
            )

            # A. Messages user réels du tour
            u_msgs = [m for m in turn["messages"] if EchoCompactionEngine.is_real_user_turn(m)]
            for u_idx, m in enumerate(u_msgs):
                msg_id = m.get("id")
                if not msg_id and m is (messages[-1] if messages else None):
                    msg_id = meta.get("_echo_user_msg_id") or meta.get("user_message_id")
                updated_at = m.get("updated_at")
                u_parent_id = (
                    branch_parent_map.get(str(msg_id))
                    if msg_id
                    else (meta.get("_echo_user_msg_parent_id") if m is (messages[-1] if messages else None) else None)
                )
                is_current_draft_target = (
                    m is (messages[-1] if messages else None)
                    and meta.get("_echo_user_parts_draft") is not None
                )
                u_parts = self.user_data_manager.get_shadow(msg_id) if msg_id else None
                if is_current_draft_target:
                    u_parts = ensure_gemini_parts(meta.get("_echo_user_parts_draft"), model_id, self.model_origin)
                    if msg_id and updated_at and u_parts:
                        self.user_data_manager.save_shadow(
                            msg_id, updated_at, u_parts, chat_id, "user", parent_id=u_parent_id
                        )
                elif u_parts:
                    u_parts = self._sync_user_shadow_in_place(
                        m, u_parts, chat_id, model_id, parent_id=u_parent_id
                    )
                else:
                    content = m.get("content") or ""
                    u_parts = ensure_gemini_parts(content, model_id, self.model_origin)
                    for p in u_parts:
                        if "text" in p and "<REQUETE_UTILISATEUR>" not in p["text"] and not p["text"].strip().startswith("<artifact"):
                            p["text"] = f"<REQUETE_UTILISATEUR>\n{p['text']}\n</REQUETE_UTILISATEUR>"
                    u_parts = ensure_gemini_parts(u_parts, model_id, self.model_origin)
                    if msg_id and updated_at and u_parts:
                        self.user_data_manager.save_shadow(
                            msg_id, updated_at, u_parts, chat_id, "user", parent_id=u_parent_id
                        )

                if len(final_contents) > len(ckpt_prefix) and final_contents[-1].get("role") == "user":
                    final_contents[-1]["parts"] = EchoCompactionEngine.merge_consecutive_user_parts(
                        final_contents[-1]["parts"], u_parts
                    )
                else:
                    final_contents.append({"role": "user", "parts": u_parts})

            # B. Sous-messages non-user du tour (assistant, tool, ou user image synthétique)
            non_u_msgs = [
                m for m in turn["messages"]
                if not EchoCompactionEngine.is_real_user_turn(m)
                and m.get("role") != "system"
            ]
            if not non_u_msgs:
                continue

            turn_asst_id = next(
                (m.get("_echo_turn_asst_id") or m.get("id") for m in reversed(non_u_msgs) if m.get("_echo_turn_asst_id") or m.get("id")),
                meta.get("message_id") if is_in_flight_tool_turn else None,
            )
            turn_asst_ts = next((m.get("_echo_turn_asst_ts") or m.get("updated_at") for m in reversed(non_u_msgs) if m.get("_echo_turn_asst_ts") or m.get("updated_at")), None)
            last_turn_u_id = next((um.get("id") for um in reversed(u_msgs) if um.get("id")), None)
            turn_asst_parent_id = (
                branch_parent_map.get(str(turn_asst_id))
                if turn_asst_id and str(turn_asst_id) in branch_parent_map
                else (str(last_turn_u_id) if last_turn_u_id else None)
            )

            existing_asst_sh = self.user_data_manager.get_shadow(turn_asst_id) if turn_asst_id else None
            is_multi_sh = isinstance(existing_asst_sh, list) and len(existing_asst_sh) > 0 and isinstance(existing_asst_sh[0], dict) and "role" in existing_asst_sh[0]
            has_tool_msgs = any(m.get("role") == "tool" for m in non_u_msgs)
            sh_has_tool_resp = is_multi_sh and any(
                any(
                    isinstance(p, dict)
                    and "functionResponse" in p
                    and not _is_internal_cognitive_func_response(p["functionResponse"])
                    for p in msg.get("parts", [])
                )
                for msg in existing_asst_sh
            )

            if not is_in_flight_tool_turn and is_multi_sh and (not has_tool_msgs or sh_has_tool_resp):
                last_owui_asst = next(
                    (m for m in reversed(non_u_msgs) if m.get("role") in ("assistant", "model")),
                    None,
                )
                existing_asst_sh = self._sync_assistant_shadow_in_place(
                    last_owui_asst,
                    existing_asst_sh,
                    turn_asst_id,
                    turn_asst_ts,
                    chat_id,
                    model_id,
                    parent_id=turn_asst_parent_id,
                )
                final_contents.extend(existing_asst_sh)
                continue

            last_asst_idx = -1
            for i_m, m_cand in enumerate(non_u_msgs):
                if m_cand.get("role") in ("assistant", "model"):
                    last_asst_idx = i_m

            turn_asst_msgs: List[Dict] = []
            k = 0
            if (
                is_in_flight_tool_turn
                and is_multi_sh
                and last_asst_idx >= 0
                and existing_asst_sh[-1].get("role") == "model"
                and any(isinstance(p, dict) and "functionCall" in p for p in existing_asst_sh[-1].get("parts", []))
            ):
                turn_asst_msgs = list(existing_asst_sh)
                k = last_asst_idx + 1
            elif is_multi_sh:
                for sh_idx, msg in enumerate(existing_asst_sh):
                    if _is_internal_cognitive_shadow_step(existing_asst_sh, sh_idx):
                        turn_asst_msgs.append(msg)
                    else:
                        break
                k = 0
            while k < len(non_u_msgs):
                cur_m = non_u_msgs[k]
                cur_role = cur_m.get("role")
                if cur_role == "tool":
                    aggregated_tool_parts = []
                    while k < len(non_u_msgs) and non_u_msgs[k].get("role") == "tool":
                        m_tool = non_u_msgs[k]
                        content_tool = m_tool.get("content") or ""
                        call_id = m_tool.get("tool_call_id")
                        bridge = self.user_data_manager.get_tool_call(call_id) if call_id else None
                        func_name = (bridge.get("function_name") or bridge.get("name")) if bridge else "unknown"
                        rich_tool_parts = unbox_tool_output(func_name, content_tool, model_id, self.model_origin, call_id)
                        aggregated_tool_parts.extend(rich_tool_parts)
                        k += 1
                    turn_asst_msgs.append({"role": "user", "parts": ensure_gemini_parts(aggregated_tool_parts, model_id, self.model_origin)})
                elif cur_role == "user":
                    # Image synthétique d'outil
                    turn_asst_msgs.append({"role": "user", "parts": ensure_gemini_parts(cur_m.get("content") or "", model_id, self.model_origin)})
                    k += 1
                else:
                    # assistant / model
                    content_raw = cur_m.get("content") or ""
                    content_clean, _ = split_thought_process(content_raw if isinstance(content_raw, str) else str(content_raw or ""))
                    tool_calls = cur_m.get("tool_calls", [])
                    try:
                        active_engine, _, _ = EchoEngineRouter().resolve_binding(
                            self.user_id, self.model_origin or MODEL_ZEPHYR, chat_id=chat_id
                        )
                    except Exception:
                        active_engine = get_engine("gemini-codeassist")
                    turn_cont = self.user_data_manager.get_turn_continuity_state(turn_asst_id) if turn_asst_id else {}
                    if not turn_cont and tool_calls:
                        for tc in tool_calls:
                            cb = self.user_data_manager.get_tool_call(tc.get("id")) if tc.get("id") else None
                            if cb and cb.get("continuity_state"):
                                turn_cont = cb["continuity_state"]
                                break

                    text_parts = ensure_gemini_parts(content_clean, model_id, self.model_origin)
                    parsed_tc = []
                    if tool_calls:
                        for tc in tool_calls:
                            raw_args = tc.get("function", {}).get("arguments", "{}")
                            if not raw_args:
                                raw_args = "{}"
                            try:
                                args = orjson.loads(raw_args)
                            except Exception:
                                args = {}
                            call_part = {"name": tc.get("function", {}).get("name"), "args": args}
                            if "id" in tc:
                                call_part["id"] = tc["id"]
                            parsed_tc.append({"functionCall": call_part})

                    restored_parts = text_parts + parsed_tc
                    restored_parts = active_engine.hydrate_turn_continuity(restored_parts, turn_cont)
                    restored_parts = ensure_gemini_parts(restored_parts, model_id, self.model_origin)
                    turn_asst_msgs.append({"role": "model", "parts": restored_parts})
                    k += 1

            final_contents.extend(turn_asst_msgs)
            if is_in_flight_tool_turn:
                body["_echo_in_flight_asst_prefix"] = list(turn_asst_msgs)
            elif turn_asst_id and turn_asst_msgs:
                pending_asst_shadows.append(
                    (turn_asst_id, turn_asst_ts, list(turn_asst_msgs), turn_asst_parent_id)
                )

        # --- SATURATION, REFUS PRÉ-VOL ET TRONCATURE ---
        logical_key_for_limit = target_model or self.model_origin or MODEL_ZEPHYR
        resolved_model_id = model_id or logical_key_for_limit
        try:
            _, active_model_spec, _ = EchoEngineRouter().resolve_binding(
                self.user_id, logical_key_for_limit, chat_id=chat_id
            )
            max_tokens = active_model_spec.max_input_tokens or ECHO_MAX_CONTEXT_SIZE
            resolved_model_id = active_model_spec.id or resolved_model_id
        except Exception:
            max_tokens = ECHO_MAX_CONTEXT_SIZE

        await _enforce_context_budget(
            final_contents,
            overhead_tokens=eff_overhead,
            max_tokens=max_tokens,
            logical_key=logical_key_for_limit,
            model_id=resolved_model_id,
            ckpt_prefix_len=len(ckpt_prefix),
            events=events,
            lang=eff_lang,
        )

        # Persistance des ombres différée après validation du budget (évite toute mutation sur refus).
        for _sh_id, _sh_ts, _sh_msgs, _sh_pid in pending_asst_shadows:
            self.user_data_manager.save_shadow(
                _sh_id,
                _sh_ts,
                _sh_msgs,
                chat_id,
                "assistant",
                parent_id=_sh_pid,
            )

        if self.logger:
            self.logger.log("context_reconstructed", final_contents)
        return final_contents


async def _enforce_context_budget(
    contents: List[Dict],
    *,
    overhead_tokens: int,
    max_tokens: int,
    logical_key: str,
    model_id: str,
    ckpt_prefix_len: int = 0,
    events: Optional[EchoEvents] = None,
    lang: Optional[str] = None,
) -> int:
    """Valide le budget contextuel, tronque en RAM si nécessaire ou lève ContextWindowExceededError."""
    thresholds = compute_context_thresholds(max_tokens, overhead_tokens)
    refusal_limit = thresholds["refusal_limit"]
    truncate_limit = thresholds["truncate_limit"]
    warning_limit = thresholds["warning_limit"]

    content_tokens = estimate_token_size(contents)
    total_est = overhead_tokens + content_tokens

    is_channel_ctx = bool(ECHO_CHANNEL_CONTEXT.get())
    # Refus strict pré-vol avant toute troncature (hors canal : élagage glissant d'abord en canal)
    if not is_channel_ctx and refusal_limit > 0 and total_est >= refusal_limit:
        raise ContextWindowExceededError(logical_key, model_id, total_est, max_tokens, refusal_limit)

    if truncate_limit > 0 and total_est > truncate_limit:
        has_system = bool(contents and contents[0].get("role") == "system")
        protected_idx = max(0, int(ckpt_prefix_len or 0)) + (1 if has_system else 0)
        while total_est > truncate_limit and len(contents) > protected_idx + 1:
            removed = smart_truncate_history(contents, protected_idx)
            if not removed:
                break
            content_tokens = max(0, content_tokens - removed)
            total_est = overhead_tokens + content_tokens

        # Re-vérification post-troncature
        if refusal_limit > 0 and total_est >= refusal_limit:
            raise ContextWindowExceededError(logical_key, model_id, total_est, max_tokens, refusal_limit)

        if events:
            await events.toast(
                echo_i18n.t("echo.pipe.truncation_active_toast", lang),
                "error",
                "ECHO V5",
            )
    elif is_channel_ctx and refusal_limit > 0 and total_est >= refusal_limit:
        raise ContextWindowExceededError(logical_key, model_id, total_est, max_tokens, refusal_limit)
    elif warning_limit > 0 and total_est > warning_limit:
        if events:
            await events.toast(
                echo_i18n.t("echo.pipe.context_limit_warning_toast", lang),
                "warning",
                "ECHO V5",
            )

    return total_est

_INTERNAL_COGNITIVE_ERROR_CODES = frozenset({
    "cognitive_escalation_required",
    "cognitive_transition_priority",
})


def _is_internal_cognitive_func_response(fr: Any) -> bool:
    if not isinstance(fr, dict):
        return False
    if fr.get("name") == ECHO_COGNITIVE_TOOL_NAME:
        return True
    resp = fr.get("response")
    return isinstance(resp, dict) and resp.get("error_code") in _INTERNAL_COGNITIVE_ERROR_CODES


def _is_internal_cognitive_user_msg(msg: Any) -> bool:
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return False
    parts = msg.get("parts") or []
    fr_parts = [p["functionResponse"] for p in parts if isinstance(p, dict) and "functionResponse" in p]
    if fr_parts:
        return all(_is_internal_cognitive_func_response(fr) for fr in fr_parts)
    return any(
        isinstance(p, dict) and '<artifact id="AEC_directive"' in str(p.get("text", ""))
        for p in parts
    )


def _is_internal_cognitive_shadow_step(shadow_msgs: List[Dict[str, Any]], idx: int) -> bool:
    msg = shadow_msgs[idx]
    if not isinstance(msg, dict):
        return False
    role = msg.get("role")
    parts = msg.get("parts") or []
    if role == "user":
        return _is_internal_cognitive_user_msg(msg)
    if role in ("model", "assistant"):
        if any(
            isinstance(p, dict) and p.get("functionCall", {}).get("name") == ECHO_COGNITIVE_TOOL_NAME
            for p in parts
        ):
            return True
        if idx + 1 < len(shadow_msgs) and _is_internal_cognitive_user_msg(shadow_msgs[idx + 1]):
            return True
    return False


# ==============================================================================
# SECTION 6 : STREAM PROCESSOR
# ==============================================================================
class StreamProcessor:
    def __init__(
        self,
        user_data_manager: UserDataManager,
        chat_id=None,
        events=None,
        logger=None,
        lang: Optional[str] = None,
        allowed_tools_whitelist: Optional[frozenset] = None,
    ):
        self.user_data_manager = user_data_manager; self.chat_id = chat_id
        self.events = events or EchoEvents(); self.logger = logger
        self.lang = lang
        self.allowed_tools_whitelist = allowed_tools_whitelist
        self.reset()

    def reset(self) -> None:
        self.usage_stats = None
        self.accumulated_text = ""
        self.accumulated_calls = []
        self.disallowed_tool_calls = []
        self.full_raw_accumulator = []
        self.raw_stream_parts = []
        self.escalation_requested = None
        # [AUTO-CONTINUE] Suivi granulaire de l'état du flux pour la détection des troncatures
        self.last_finish_reason = None
        self.is_generating_tool = False
        self.tool_call_truncated = False
        self.prompt_blocked = False
        self._in_think = False
        self._pending_tool_deltas = []
        self._buffered_none_text = ""

    def _create_tool_call_part(self, func_call: dict, tool_index: int) -> Optional[dict]:
        name = func_call["name"]
        args = func_call.get("args", {})
        if name == ECHO_COGNITIVE_TOOL_NAME:
            self.escalation_requested = args
            return None
        tc_id = f"echo-{secrets.token_hex(8)}"
        call_entry = {"id": tc_id, "name": name, "args": args}
        self.accumulated_calls.append(call_entry)
        if self.allowed_tools_whitelist is not None and name not in self.allowed_tools_whitelist:
            self.disallowed_tool_calls.append(call_entry)
        return self._build_openai_tool_call(tool_index, tc_id, name, args)

    def _build_openai_tool_call(self, tool_index: int, tc_id: str, name: str, args: dict) -> dict:
        return {"index": tool_index, "id": tc_id, "type": "function", "function": {"name": name, "arguments": orjson.dumps(args).decode('utf-8')}}

    def _filter_cascade_for_shadow(self, cascade_history: List[Dict]) -> List[Dict]:
        """
        Analyse l'historique de la cascade pour la sauvegarde du shadow.
        - Retourne la cascade entière si erreurs complexes (Tool Error, Cascade Cognitive).
        - Retourne les parties fusionnées du modèle si uniquement auto-continue (MAX_TOKENS).
        """
        is_complex = False
        for msg in cascade_history:
            if msg["role"] == "user":
                part_text = msg.get("parts", [{}])[0].get("text", "") if msg.get("parts") else ""
                if "MAX_TOKENS" not in part_text:
                    is_complex = True
                    break

        if is_complex:
            return cascade_history

        fused_parts = []
        for msg in cascade_history:
            if msg["role"] in ["model", "assistant"]:
                fused_parts.extend(msg.get("parts", []))
        if not fused_parts:
            return []
        return [{"role": "model", "parts": fused_parts}]

    async def consume(self, events_iter: AsyncGenerator[Union[str, Dict], None]) -> AsyncGenerator[Union[str, Dict], None]:
        self._in_think = False
        self._pending_tool_deltas = []
        self._buffered_none_text = ""
        async for data in events_iter:
            if isinstance(data, str):
                yield data
                continue
            try:
                self.full_raw_accumulator.append(data)
                target = data.get("response", {}) if "response" in data else data
                if "error" in target or "error" in data:
                    err_info = target.get("error") or data.get("error") or {}
                    err_code = err_info.get("code", "UNKNOWN")
                    err_msg = err_info.get(
                        "message",
                        echo_i18n.t(
                            "echo.pipe.unspecified_api_error",
                            self.lang,
                        ),
                    )
                    log.error(f"[StreamProcessor] Erreur reçue dans la trame SSE : {err_code} - {err_msg}")
                    if self._in_think:
                        self._in_think = False
                    yield echo_i18n.t(
                        "echo.pipe.sse_api_error",
                        self.lang,
                        err_code=err_code,
                        err_msg=err_msg,
                    )
                    self.accumulated_calls.clear()
                    self._pending_tool_deltas.clear()
                    return
                if "usageMetadata" in target:
                    if self.usage_stats is None:
                        self.usage_stats = {}
                    self.usage_stats.update(target["usageMetadata"])

                cand = data.get("candidates", []) or data.get("response", {}).get("candidates", [])
                if not cand and (target.get("promptFeedback") or data.get("promptFeedback")):
                    diag_empty = describe_empty_llm_response(data, lang=self.lang)
                    if diag_empty["is_prompt_blocked"]:
                        self.prompt_blocked = True
                        log.warning(
                            f"[StreamProcessor] Requête bloquée ({diag_empty['reason']}) : {diag_empty['raw_message']}"
                        )
                        if self._in_think:
                            self._in_think = False
                        yield echo_i18n.t(
                            "echo.pipe.prompt_blocked_yield",
                            self.lang,
                            summary=diag_empty["summary"],
                        )
                        self.accumulated_calls.clear()
                        self._pending_tool_deltas.clear()
                        return
                if cand:
                    finish_reason = cand[0].get("finishReason")
                    content = cand[0].get("content")
                    if cand[0].get("toolCallTruncated"):
                        self.tool_call_truncated = True
                    if finish_reason:
                        # [AUTO-CONTINUE] Capture systématique de la raison d'arrêt pour déclenchement ultérieur
                        self.last_finish_reason = finish_reason
                        if finish_reason == "STOP":
                            # Libération immédiate de l'interface Open WebUI pendant que l'API Google calcule l'usageMetadata
                            yield ""
                        elif not content and finish_reason != "MAX_TOKENS":
                            diag_empty = describe_empty_llm_response(data, lang=self.lang)
                            yield echo_i18n.t(
                                "echo.pipe.empty_response_yield",
                                self.lang,
                                summary=diag_empty["summary"],
                            )
                            self.accumulated_calls.clear()
                            self._pending_tool_deltas.clear()
                            return
                    if content:
                        for part in content.get("parts", []):
                            if isinstance(part, dict):
                                self.raw_stream_parts.append(part)
                            if part.get("thought"):
                                if not self._in_think:
                                    self._in_think = True
                                chunk_text = part.get("text", "").replace("<think>", "").replace("</think>", "")
                                if chunk_text:
                                    yield {"choices": [{"index": 0, "delta": {"reasoning_content": chunk_text}}]}
                            elif part.get("functionCall"):
                                # [AUTO-CONTINUE] Verrouillage d'état lors de la construction d'un appel d'outil
                                self.is_generating_tool = True
                                if self._in_think:
                                    self._in_think = False
                                if self.escalation_requested:
                                    self.is_generating_tool = False
                                    continue
                                tool_call = self._create_tool_call_part(part["functionCall"], len(self.accumulated_calls))
                                if tool_call:
                                    self._pending_tool_deltas.append({"choices": [{"index": 0, "delta": {"tool_calls": [tool_call]}}]})
                                # [AUTO-CONTINUE] Libération du verrou après complétion de l'appel d'outil
                                self.is_generating_tool = False
                            elif "text" in part:
                                if self.escalation_requested:
                                    continue
                                if self._in_think:
                                    self._in_think = False
                                raw_t = part["text"].replace("<think>", "").replace("</think>", "")
                                if "<EPHEMERAL_MESSAGE>" in raw_t or "CRITICAL INSTRUCTION" in raw_t:
                                    continue
                                if not self.accumulated_text:
                                    candidate = self._buffered_none_text + raw_t
                                    if candidate.strip() in ("N", "No", "Non", "None"):
                                        self._buffered_none_text = candidate
                                        continue
                                    if self._buffered_none_text:
                                        raw_t = candidate
                                        self._buffered_none_text = ""
                                self.accumulated_text += raw_t; yield raw_t
            except Exception as e:
                chunk_repr = str(data)
                if self.logger:
                    self.logger.log("stream_decode_error", {"error": str(e), "chunk": chunk_repr})
                log.error(f"[StreamProcessor] Erreur de décodage du flux: {e} - Chunk: {chunk_repr[:200]}")
                if self._in_think:
                    self._in_think = False
                yield echo_i18n.t(
                    "echo.pipe.stream_decode_error",
                    self.lang,
                    error=str(e),
                )
        if self._in_think:
            self._in_think = False
        if self._buffered_none_text:
            if (self._pending_tool_deltas or self.escalation_requested or self.disallowed_tool_calls) and self._buffered_none_text.strip() == "None":
                pass
            else:
                self.accumulated_text += self._buffered_none_text
                yield self._buffered_none_text
        if not self.escalation_requested and not self.disallowed_tool_calls and self._pending_tool_deltas:
            for delta_chunk in self._pending_tool_deltas:
                yield delta_chunk
        if self.logger:
            self.logger.log("api_response", self.full_raw_accumulator)

# ==============================================================================
# SECTION 8 : LE PIPE
# ==============================================================================

# =============================================================================
# BRIDGE TOOLS : _TOOLS_CACHE
# =============================================================================
# Problème fondamental OWUI :
#   OWUI injecte __tools__ (dict {fn_name: {callable, spec, tool_id}}) dans le
#   Pipe lorsque des outils sont associés au modèle. Ce dict contient les
#   callables Python réels prêts à être appelés.
#
#   En revanche, OWUI NE propage PAS ces callables aux tool callables (ex:
#   delegate_to_agent). Chaque outil reçoit un __metadata__ vierge, déconnecté
#   des modifications faites par le Pipe.
#
# Solution : le Pipe stocke __tools__[chat_id] dans ce dict module-level.
#   Comme le Pipe et tous les outils s'exécutent dans le même processus Python,
#   agent_engine_tool peut accéder à ce cache via sys.modules["function_echo_orchestrator"].
#
# Durée de vie : le cache persiste tant que le processus uvicorn tourne.
#   En cas de redémarrage, il est reconstitué au premier message de chaque chat.
# =============================================================================


class Pipe:
    class Valves(BaseModel):
        DEBUG_MODE: bool = Field(default=False, description="Active le mode de débogage avancé (logs détaillés dans data_dir).")

    class UserValves(BaseModel):
        model_config = ConfigDict(extra="ignore")

        COGNITIVE_MODE: Literal["AUTO", "MANUAL"] = Field(
            default="AUTO",
            description="Mode : AUTO (dynamique) ou MANUAL (fixe)."
        )
        COGNITIVE_MODEL: Literal["MODEL_ZEPHYR", "MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA"] = Field(
            default="MODEL_ATHENA",
            description="Cible : plafond en AUTO, forcé en MANUAL."
        )
        THINKING_POLICY: ECHO_THINKING_POLICY_LITERAL = Field(
            default=ECHO_THINKING_POLICY_DEFAULT,
            description=(
                "Effort de réflexion de l'orchestrateur : AUTO (nominal + boost ponctuel sur le tour), "
                "DEFAULT (nominal fixe), CUT (-1 cran fixe), BOOST (+1 cran fixe), MAX (maximum supporté)."
            )
        )
        MAX_CASCADE_ATTEMPTS: int = Field(default=5, ge=3, le=10, description="Cascades maximales par tour.")
        ECHO_AUTO_CONTINUE_MAX: int = Field(default=2, ge=1, le=10, description="Relances max sur interruption (MAX_TOKENS).")

        @model_validator(mode="wrap")
        @classmethod
        def _migrate_legacy_valves(cls, data: Any, handler: Any) -> Any:
            leg_prio, leg_paid = None, None
            if isinstance(data, dict):
                data = dict(data)
                leg_prio = data.pop("API_PRIORITY", None)
                leg_paid = data.pop("ENABLE_PAID_CREDITS", None)
                if "MODEL_SELECTION" in data:
                    legacy_val = data.pop("MODEL_SELECTION")
                    if "COGNITIVE_MODE" not in data or "COGNITIVE_MODEL" not in data:
                        mode, mod = parse_model_policy(str(legacy_val))
                        data.setdefault("COGNITIVE_MODE", mode)
                        data.setdefault("COGNITIVE_MODEL", mod)
            inst = handler(data)
            if leg_prio is not None and str(leg_prio).strip():
                object.__setattr__(inst, "_legacy_api_priority_val", str(leg_prio).strip())
            if leg_paid is not None:
                object.__setattr__(inst, "_legacy_paid_credits_val", bool(leg_paid))
            return inst

        @property
        def _legacy_api_priority(self) -> Optional[str]:
            return self.__dict__.get("_legacy_api_priority_val")

        @property
        def _legacy_paid_credits(self) -> Optional[bool]:
            return self.__dict__.get("_legacy_paid_credits_val")

    def __init__(self):
        self.valves, self.data_dir = self.Valves(), "/app/backend/data"

    async def pipe(self, body: dict, __user__: dict = None, __metadata__: dict = None, __event_emitter__: Optional[any] = None, __event_call__: Optional[Any] = None, __request__: Optional[Any] = None, __tools__: list = None, **kwargs) -> AsyncGenerator[Union[str, Dict], None]:

        # ==============================================================================
        # COUPE-CIRCUIT (FAST-TRACK) : Tâches d'arrière-plan Open WebUI
        # ==============================================================================
        safe_metadata = __metadata__ or {}
        _pipe_uid = __user__.get("id") if isinstance(__user__, dict) else None
        _meta_vars = (
            safe_metadata.get("variables")
            if isinstance(safe_metadata, dict)
            else None
        ) or (
            (body.get("metadata") or {}).get("variables")
            if isinstance(body.get("metadata"), dict)
            else None
        )
        lang = echo_i18n.resolve_backend_lang(
            request=__request__, user_id=_pipe_uid, meta_vars=_meta_vars
        )
        if safe_metadata.get("task") is not None:
            gemini_contents = []
            for msg in body.get("messages", []):
                if msg.get("role") == "system":
                    continue
                role = "user" if msg.get("role") == "user" else "model"
                parts = ensure_gemini_parts(msg.get("content") or "")

                if gemini_contents and gemini_contents[-1]["role"] == role:
                    # Fusion des rôles consécutifs (Gemini API l'exige)
                    gemini_contents[-1]["parts"].extend([{"text": "\n\n"}] + parts)
                else:
                    gemini_contents.append({
                        "role": role,
                        "parts": parts
                    })

            task_id = str(safe_metadata.get("task", ""))
            if "." in task_id:
                task_id = task_id.split(".")[-1].lower()

            task_schema = FAST_TRACK_TASK_SCHEMAS.get(task_id)

            if task_id == "tags_generation":
                user_id = __user__.get("id") if __user__ else None
                chat_id = safe_metadata.get("chat_id")
                known_user_tags = []
                current_chat_tags = []
                try:
                    from open_webui.models.tags import Tags
                    from open_webui.models.chats import Chats
                    if user_id:
                        user_tag_objs = await Tags.get_tags_by_user_id(user_id) if hasattr(Tags, "get_tags_by_user_id") else []
                        known_user_tags = [t.name for t in user_tag_objs]
                    if chat_id and user_id:
                        chat_obj = None
                        if hasattr(Chats, "get_chat_metadata_by_id"):
                            meta_obj = await Chats.get_chat_metadata_by_id(chat_id)
                            if meta_obj is not None and hasattr(meta_obj, "user_id") and hasattr(meta_obj, "meta"):
                                chat_obj = meta_obj if getattr(meta_obj, "user_id", None) == user_id else None
                            elif hasattr(Chats, "get_chat_by_id_and_user_id"):
                                chat_obj = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
                        elif hasattr(Chats, "get_chat_by_id_and_user_id"):
                            chat_obj = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
                        current_chat_tags = (chat_obj.meta or {}).get("tags", []) if chat_obj else []
                except Exception as tag_ctx_err:
                    log.warning(f"[ECHO-ORCHESTRATOR] Impossible de charger le contexte tags: {tag_ctx_err}")

                reconcile_directive = (
                    "\n\n### Réconciliation et Cohérence des Étiquettes\n"
                    f"- Catalogue des étiquettes existantes de l'Utilisateur : {json.dumps(known_user_tags, ensure_ascii=False)}\n"
                    f"- Étiquettes actuelles de cette discussion : {json.dumps(current_chat_tags, ensure_ascii=False)}\n"
                    "Directives strictes :\n"
                    "1. Rédiger TOUTES les étiquettes EXCLUSIVEMENT en anglais (minuscules, tiret du bas '_' au singulier).\n"
                    "2. Granularité : Privilégier des étiquettes informatives et distinctives (technologies, méthodes, outils, concepts métiers, objets d'étude).\n"
                    "3. Le catalogue sert de référence d'harmonisation pour réutiliser les termes exacts et éviter les quasi-synonymes, mais DOIT laisser place à de NOUVELLES étiquettes distinctives dès qu'un concept clé distinct le justifie.\n"
                    "4. CONSERVER les étiquettes actuelles de cette discussion si les thèmes correspondants demeurent pertinents dans l'échange.\n"
                    "5. Quota : retourner un objet JSON contenant entre 2 et 16 étiquettes au total."
                )
                if gemini_contents and gemini_contents[-1]["parts"]:
                    gemini_contents[-1]["parts"].append({"text": reconcile_directive})

            payload = {"contents": gemini_contents}

            try:
                # Appel direct au modèle ZEPHYR via EchoEngineRouter (LANE_BACKGROUND)
                res = await EchoEngineRouter().call(
                    __user__["id"] if __user__ else "system",
                    MODEL_ZEPHYR,
                    payload,
                    chat_id="stateless_bypass",
                    lane=LANE_BACKGROUND,
                    requested_thinking=ECHO_THINKING_LIGHT_TASK,
                    requested_max_output=8192,
                    response_schema=task_schema,
                    is_json=bool(task_schema),
                )
                try:
                    parts_out = res.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    raw_text = "".join(
                        p.get("text", "") for p in parts_out
                        if isinstance(p, dict) and not p.get("thought")
                    )
                    text, _ = split_thought_process(raw_text)
                    if text:
                        yield text
                except (KeyError, IndexError):
                    pass
            except Exception as e:
                yield echo_i18n.t(
                    "echo.pipe.fast_track_error", lang, error=str(e)
                )
            return

        # ==============================================================================
        # SUITE NORMALE DU PIPE ECHO (Agentivité, RAG, Outils...)
        # ==============================================================================
        if not __user__:
            yield echo_i18n.t("echo.pipe.missing_identity", lang); return
        user_valves = __user__.get("valves") or self.UserValves()
        chat_id = kwargs.get("__chat_id__") or body.get("chat_id") or (__metadata__.get("chat_id") if __metadata__ else None)
        events = EchoEvents(__event_emitter__, user_id=__user__["id"], chat_id=chat_id)
        orch = Orchestrator(self.valves, user_valves, self.data_dir, __user__["id"], chat_id)

        # Injection politiques Pipe → __metadata__ (non propagé aux outils par OWUI, conservé pour usage interne pipe)
        if __metadata__ is None:
            __metadata__ = {}
        caller_chan_ctx = ECHO_CHANNEL_CONTEXT.get()
        chan_ctx = resolve_active_channel_context(__user__["id"], chat_id, __metadata__)
        chan_token = ECHO_CHANNEL_CONTEXT.set(chan_ctx) if chan_ctx else None
        turn_token = None
        turn_t0 = time.perf_counter()
        turn_trace_id = ""
        turn_span_id = ""
        turn_status = "ok"
        turn_completed = False
        try:
            model_policy = f"{user_valves.COGNITIVE_MODE}:{user_valves.COGNITIVE_MODEL}"
            __metadata__["_echo_model_policy"] = model_policy
            __metadata__["_echo_enable_paid_credits"] = bool(user_valves._legacy_paid_credits)

            # -----------------------------------------------------------------------
            # INJECTION DES OUTILS (bridge __tools__ → _TOOLS_CACHE)
            # -----------------------------------------------------------------------
            # OWUI injecte __tools__ dans le Pipe sous deux formes selon la version :
            #   1. dict {fn_name: {tool_id, callable, spec, metadata}}  ← observé en production
            #   2. list[ToolUserModel] avec attribut .specs             ← doc officielle
            #      Contient les specs OpenAI mais PAS les callables.
            #
            # Dans le cas 1 (dict), on stocke dans _TOOLS_CACHE[chat_id] pour que
            # agent_engine_tool puisse y accéder sans passer par __metadata__.
            # Dans le cas 2 (list), on extrait les specs pour construire _echo_body_tools,
            # mais les callables devront être reconstruits via sys.modules dans agent_engine_tool.
            import logging as _plog
            _log_pipe = _plog.getLogger("echo.pipe")

            if isinstance(__tools__, dict) and __tools__:
                # Cas 1 — dict avec callables (production ECHO)
                __metadata__["_echo_tools_dict"] = __tools__          # Conservé pour compatibilité
                __metadata__["_echo_body_tools"] = [                  # Specs format OpenAI
                    {"type": "function", "function": v["spec"]}
                    for v in __tools__.values()
                    if isinstance(v, dict) and "spec" in v
                ]
                # Bridge principal : stockage dans le cache module-level
                if chat_id:
                    register_chat_tools(chat_id, __tools__)
                    _log_pipe.debug("_TOOLS_CACHE[%s] = %d outils", chat_id, len(__tools__))

            elif isinstance(__tools__, list) and __tools__:
                # Cas 2 — list[ToolUserModel] sans callables
                __metadata__["_echo_tools_dict"] = {}
                _specs: list = []
                for _tm in __tools__:
                    for _sp in (getattr(_tm, "specs", None) or (_tm.get("specs") if isinstance(_tm, dict) else []) or []):
                        _specs.append({"type": "function", "function": _sp})
                __metadata__["_echo_body_tools"] = _specs

            else:
                # Aucun outil injecté (modèle sans outils associés ou fallback OpenAI)
                __metadata__["_echo_tools_dict"] = {}
                __metadata__["_echo_body_tools"] = body.get("tools", [])

            if chan_ctx:
                __metadata__["_echo_body_tools"] = filter_tools_for_channel(
                    __metadata__.get("_echo_body_tools"), chan_ctx
                ) or []

            # Rafraîchissement des closures de tour sur les callables cachés dans _TOOLS_CACHE[chat_id]
            if chat_id and chat_id in _TOOLS_CACHE and isinstance(_TOOLS_CACHE[chat_id], dict):
                fresh_closures = {
                    "__user__": __user__,
                    "__metadata__": __metadata__,
                    "__event_emitter__": __event_emitter__,
                    "__event_call__": __event_call__ or kwargs.get("__event_call__"),
                }
                register_chat_tools(chat_id, None, fresh_closures=fresh_closures)

            # Log diagnostic (DEBUG uniquement, ne pas laisser en WARNING en production)
            if isinstance(__tools__, dict):
                _tools_info = f"dict({len(__tools__)} keys) — sample: {list(__tools__.keys())[:3]}"
            elif isinstance(__tools__, list):
                _first_type = type(__tools__[0]).__name__ if __tools__ else "empty"
                _tools_info = f"list({len(__tools__)} items, item[0]={_first_type})"
            else:
                _tools_info = f"{type(__tools__).__name__}: {__tools__}"
            _log_pipe.debug(
                "pipe [tools]: %s | _body_tools=%s | cache=%s",
                _tools_info,
                len(__metadata__.get("_echo_body_tools", [])),
                len(_TOOLS_CACHE.get(chat_id, {})),
            )

            # Persistance identity.db → lu par clamp_model() côté outils (fallback SQLite)
            if not (chan_ctx and chan_ctx.get("role") == "echo_0"):
                _settings = EchoStateManager(user_id=__user__["id"])
                _settings.save_setting("model_policy", model_policy)

            turn_admin_cfg = load_admin_models_config()
            turn_user_bindings = orch.user_data_manager.state_manager.get_user_model_bindings()
            has_user_pantheon = isinstance(turn_user_bindings, dict) and any(
                k in ECHO_MODELS_REGISTRY and isinstance(v, dict) and str(v.get("engine_id") or v.get("engine") or "").strip()
                for k, v in turn_user_bindings.items()
            )
            is_pantheon_v2 = is_admin_pantheon_explicit() or has_user_pantheon
            router = EchoEngineRouter()
            _chat_probes: List[str] = []
            for _cand_pk in (user_valves.COGNITIVE_MODEL, "MODEL_APOLLO", "MODEL_ZEPHYR", "MODEL_PROMETHEUS", "MODEL_ATHENA"):
                if _cand_pk and _cand_pk in ECHO_MODELS_REGISTRY and _cand_pk not in _chat_probes:
                    _chat_probes.append(_cand_pk)
            _is_stream_mocked = EchoGeminiClient.stream is not _ORIG_GEMINI_STREAM
            active_engine = None
            _has_init_cred = False
            _last_resolve_err: Optional[EngineRoleUnavailableError] = None
            for _pk in _chat_probes:
                try:
                    _eng, _, _ = router.resolve_binding(
                        __user__["id"],
                        _pk,
                        chat_id=chat_id,
                        bindings_override=turn_user_bindings,
                        admin_config_override=turn_admin_cfg,
                    )
                except EngineRoleUnavailableError as _err:
                    _last_resolve_err = _err
                    continue
                if active_engine is None:
                    active_engine = _eng
                    if _is_stream_mocked:
                        break
                if router.has_active_credentials(__user__["id"], logical_model_key=_pk, chat_id=chat_id):
                    active_engine = _eng
                    _has_init_cred = True
                    break
            if active_engine is None:
                raise (_last_resolve_err or EngineRoleUnavailableError("MODEL_APOLLO", "chat"))
            if not _is_stream_mocked and not _has_init_cred:
                turn_status = "error"
                yield echo_i18n.t("echo.pipe.auth_required", lang)
                return

            if chat_id and chat_id not in ("_new", "stateless_bypass") and not _is_stream_mocked and not is_pantheon_v2:
                try:
                    orch.user_data_manager.state_manager.set_session_engine_id(
                        active_engine.spec.engine_id, only_if_unset=True
                    )
                except Exception:
                    pass
            turn_sealed_eid = active_engine.spec.engine_id
            _sealed_override = None if is_pantheon_v2 else turn_sealed_eid

            # --- [NOUVEAU] ROUTAGE DYNAMIQUE (Fluctuation Continue) ---
            is_auto = user_valves.COGNITIVE_MODE == "AUTO"
            selected_model = user_valves.COGNITIVE_MODEL
            last_model = orch.user_data_manager.get_last_active_model()
            is_thinking_auto = (not chan_ctx) and (user_valves.THINKING_POLICY == "AUTO")
            turn_thinking_boost = False

            # Reverse-lookup (Auto-heal SQLite)
            if last_model and last_model != "aucun" and last_model not in ECHO_MODELS_REGISTRY:
                _found_model = False
                if last_model in active_engine.spec.models:
                    for lk, mid in active_engine.spec.default_role_models.items():
                        if mid == last_model:
                            last_model = lk
                            _found_model = True
                            break
                if not _found_model:
                    for logical_key, config in ECHO_MODELS_REGISTRY.items():
                        if last_model in [config.get("ai_studio_id"), config.get("ca_model_id")]:
                            last_model = logical_key
                            _found_model = True
                            break
                if not _found_model:
                    last_model = MODEL_ZEPHYR  # Fallback sécurisé pour les orphelins

            def _get_ui_display(model_key: str, is_fallback: bool = False, boost: Optional[bool] = None) -> str:
                try:
                    eng, m_spec, opts = router.resolve_binding(
                        __user__["id"],
                        model_key,
                        chat_id=chat_id,
                        bindings_override=turn_user_bindings,
                        admin_config_override=turn_admin_cfg,
                        sealed_engine_id_override=_sealed_override,
                    )
                    disp_id = (
                        (ECHO_MODELS_REGISTRY.get(model_key, {}).get("ai_studio_id") or m_spec.id)
                        if eng.spec.engine_id.startswith("gemini-") and eng.spec.model_selection_mode == "static"
                        else m_spec.id
                    )
                    eff_boost = turn_thinking_boost if boost is None else bool(boost)
                    is_channel_turn = bool(chan_ctx)
                    if m_spec.thinking is not None:
                        req_lvl = (
                            ECHO_CHANNEL_THINKING_LEVEL
                            if is_channel_turn
                            else (str(opts.get("thinking_level") or "").strip() or None)
                        )
                        if not req_lvl and not (m_spec.thinking.default_level or "").strip():
                            eff_thinking = "auto"
                        else:
                            eff_thinking = m_spec.thinking._choose_level(
                                requested_level=req_lvl,
                                policy=(None if is_channel_turn else user_valves.THINKING_POLICY),
                                boost=(eff_boost and not is_channel_turn),
                                is_fallback_cascade=is_fallback,
                            )
                    else:
                        eff_thinking = "none"
                    if eng.spec.service_tiers is not None:
                        raw_prio = user_valves._legacy_api_priority or opts.get("service_tier") or eng.spec.service_tiers.default_tier
                        eff_priority = str(raw_prio).strip().lower()
                        return f"{model_key} [{disp_id} · {eff_thinking} - {eff_priority}]"
                    return f"{model_key} [{disp_id} · {eff_thinking}]"
                except Exception:
                    return model_key

            def _filter_models_by_capacity(
                candidates: List[str],
                req_tokens: int,
                fallback_key: Optional[str] = None,
            ) -> List[str]:
                if req_tokens <= 0 or not candidates:
                    return list(candidates)
                fitting: List[str] = []
                for cand in candidates:
                    try:
                        max_in, _ = router.get_context_limits(__user__["id"], cand, chat_id=chat_id)
                        if isinstance(max_in, int) and max_in > 0:
                            if compute_context_thresholds(max_in)["refusal_limit"] > req_tokens:
                                fitting.append(cand)
                        else:
                            fitting.append(cand)
                    except Exception:
                        fitting.append(cand)
                if fitting:
                    return fitting
                return [fallback_key] if fallback_key else []

            allowed_for_policy = get_allowed_models(model_policy)
            incoming_msgs = body.get("messages", [])
            is_tool_continuation = bool(incoming_msgs and incoming_msgs[-1].get("role") == "tool")
            _last_stats_init = orch.user_data_manager.get_last_context_stats()
            init_session_tokens = int((_last_stats_init or {}).get("promptTokenCount") or 0)
            if init_session_tokens <= 0 and incoming_msgs:
                init_session_tokens = estimate_token_size(incoming_msgs)

            if is_tool_continuation:
                # Sous-tour d'outil : Le modèle actif poursuit le traitement de son propre outil.
                # L'origine du tour utilisateur est préservée via le Verrou de Tour (interdiction d'écraser avec last_model).
                target_model = (last_model or MODEL_ZEPHYR) if is_auto else selected_model
                saved_turn_origin = orch.user_data_manager.state_manager.get_session_setting("turn_origin_model")
                origine_model = saved_turn_origin if saved_turn_origin else (last_model or "aucun")
                saved_boost = orch.user_data_manager.state_manager.get_session_setting("turn_thinking_boost")
                turn_thinking_boost = bool(
                    is_thinking_auto and str(saved_boost or "").strip().lower() in ("1", "true", "boost")
                )
            elif is_auto:
                # Nouveau tour utilisateur : Calcul normal de la cible et fixation du Verrou de Tour
                turn_thinking_boost = False
                ceiling = selected_model
                if last_model and last_model != "aucun":
                    # Clamping dynamique via la hiérarchie du SSOT
                    last_hierarchy = ECHO_MODELS_REGISTRY.get(last_model, {}).get("hierarchy")
                    ceiling_hierarchy = ECHO_MODELS_REGISTRY.get(ceiling, {}).get("hierarchy")
                    last_hierarchy = last_hierarchy if last_hierarchy is not None else -1
                    ceiling_hierarchy = ceiling_hierarchy if ceiling_hierarchy is not None else -1
                    if last_hierarchy > ceiling_hierarchy:
                        target_model = ceiling
                    else:
                        target_model = last_model
                    origine_model = last_model
                else:
                    target_model = MODEL_ZEPHYR
                    origine_model = "aucun"

                # Filtre capacitaire AUTO : ne jamais démarrer sur un palier incapable d'accueillir la session.
                if init_session_tokens > 0:
                    def _model_hier(m_key: str) -> int:
                        h_val = ECHO_MODELS_REGISTRY.get(m_key, {}).get("hierarchy")
                        return h_val if h_val is not None else -1

                    _t_h = _model_hier(target_model)
                    _c_h = _model_hier(ceiling)
                    _init_candidates = [
                        m for m in allowed_for_policy
                        if _t_h <= _model_hier(m) <= _c_h
                    ] or [target_model]
                    _fitting_init = _filter_models_by_capacity(_init_candidates, init_session_tokens, fallback_key=ceiling)
                    if _fitting_init and target_model not in _fitting_init:
                        target_model = _fitting_init[0]

                if last_model and last_model != "aucun":
                    await events.status(
                        echo_i18n.t(
                            "echo.pipe.resuming_context",
                            lang,
                            display=_get_ui_display(target_model),
                        )
                    )
                else:
                    await events.status(
                        echo_i18n.t(
                            "echo.pipe.initializing_session",
                            lang,
                            display=_get_ui_display(target_model),
                        )
                    )
                # Enregistrement du Verrou de Tour pour les sous-tours d'outils subséquents
                orch.user_data_manager.state_manager.save_session_setting("turn_origin_model", origine_model)
                orch.user_data_manager.state_manager.save_session_setting("turn_thinking_boost", "0")
            else:
                turn_thinking_boost = False
                target_model = selected_model
                origine_model = last_model if last_model else "aucun"
                orch.user_data_manager.state_manager.save_session_setting("turn_origin_model", origine_model)
                orch.user_data_manager.state_manager.save_session_setting("turn_thinking_boost", "0")
                await events.status(
                    echo_i18n.t(
                        "echo.pipe.model_fixed",
                        lang,
                        display=_get_ui_display(target_model),
                    )
                )

            # L'origine est passée à l'Orchestrateur pour la résolution des placeholders
            orch.model_origin = origine_model

            # Reconstruction contexte (Bit-Perfect) avec refus pré-vol strict
            try:
                context = await orch.prepare_context(body, chat_id, target_model, __metadata__, events, lang=lang)
            except ContextWindowExceededError as ctx_err:
                turn_status = "error"
                await events.toast(
                    echo_i18n.t(
                        "echo.pipe.context_exceeded_refused_toast",
                        lang,
                        current=ctx_err.estimated_tokens,
                        limit=ctx_err.max_input_tokens,
                        model=ctx_err.model_id,
                    ),
                    "error",
                    "ECHO",
                )
                yield echo_i18n.t(
                    "echo.pipe.context_exceeded_refused_msg",
                    lang,
                    current=ctx_err.estimated_tokens,
                    limit=ctx_err.max_input_tokens,
                    model=ctx_err.model_id,
                )
                return

            if target_model and origine_model and target_model != origine_model and origine_model != "aucun":
                orch._mutate_context_identity(context, target_model, origine_model)

            # --- [NOUVEAU] CONFIGURATION CASCADE ---
            max_cascade_attempts = user_valves.MAX_CASCADE_ATTEMPTS
            cascade_attempt = 0
            # [AUTO-CONTINUE] Initialisation des compteurs de relance pour sécuriser la boucle de génération
            max_auto_continue = user_valves.ECHO_AUTO_CONTINUE_MAX
            auto_continue_attempts = 0
            cumulative_usage_stats = {"promptTokenCount": 0, "cachedContentTokenCount": 0, "candidatesTokenCount": 0, "thoughtsTokenCount": 0, "totalTokenCount": 0}

            # [NOUVEAU] HISTORIQUE DE CASCADE POUR SUTURE & SHADOW
            cascade_history = []
            meta_init = {**(__metadata__ or {}), **body.get("metadata", {})}
            user_msg_id = meta_init.get("_echo_user_msg_id") or meta_init.get("user_message_id")
            asst_msg_id = kwargs.get("__message_id__") or meta_init.get("message_id")
            suture_msg_id = asst_msg_id or user_msg_id
            try:
                from echo_telemetry import get_current_trace_context, new_trace_id, new_span_id
                _incoming_trace = get_current_trace_context() or {}
                turn_trace_id = str(_incoming_trace.get("trace_id") or "") or new_trace_id()
                turn_span_id = new_span_id()
            except Exception:
                turn_trace_id = ""
                turn_span_id = ""
            turn_token = ECHO_TURN_CONTEXT.set({
                "chat_id": chat_id,
                "user_id": (__user__ or {}).get("id", ""),
                "user_message_id": user_msg_id,
                "assistant_message_id": asst_msg_id,
                "trace_id": turn_trace_id,
                "span_id": turn_span_id,
            })
            failed_models_this_turn = set()
            applied_model = target_model
            is_fallback_cascade = False
            lowest_tier_guard_strikes = 0
            last_emitted_model: Optional[str] = None
            reasoning_open_in_stream = False
            current_engine = active_engine
            current_engine_id = active_engine.spec.engine_id

            def _is_model_available(m_key: str) -> bool:
                try:
                    router.resolve_binding(
                        __user__["id"],
                        m_key,
                        chat_id=chat_id,
                        bindings_override=turn_user_bindings,
                        admin_config_override=turn_admin_cfg,
                        sealed_engine_id_override=_sealed_override,
                    )
                    if not _is_stream_mocked:
                        return bool(
                            router.has_active_credentials(
                                __user__["id"], logical_model_key=m_key, chat_id=chat_id
                            )
                        )
                    return True
                except Exception:
                    return False

            while cascade_attempt < max_cascade_attempts:
                cascade_attempt += 1
                needs_reasoning_sep = reasoning_open_in_stream
                current_binding_opts: Dict[str, Any] = {}
                try:
                    _iter_eng, _, _iter_opts = router.resolve_binding(
                        __user__["id"],
                        target_model,
                        chat_id=chat_id,
                        bindings_override=turn_user_bindings,
                        admin_config_override=turn_admin_cfg,
                        sealed_engine_id_override=_sealed_override,
                    )
                    current_engine = _iter_eng
                    current_engine_id = _iter_eng.spec.engine_id
                    if isinstance(_iter_opts, dict):
                        current_binding_opts = _iter_opts
                except Exception:
                    pass
                _raw_slot_mot = current_binding_opts.get("max_output_tokens")
                is_auto_max_output = not bool(chan_ctx)
                if not chan_ctx and _raw_slot_mot is not None and not isinstance(_raw_slot_mot, bool):
                    try:
                        _mot_str = str(_raw_slot_mot).strip() if isinstance(_raw_slot_mot, str) else _raw_slot_mot
                        is_auto_max_output = int(_mot_str) <= 0
                    except (TypeError, ValueError):
                        is_auto_max_output = True

                # 0. Diffusion temps réel du modèle actif vers la pastille UI
                if target_model and target_model != last_emitted_model:
                    last_emitted_model = target_model
                    if chat_id:
                        try:
                            from echo_window_manager import get_window_manager
                            await get_window_manager().broadcast_active_model(
                                __user__["id"], chat_id, target_model
                            )
                        except Exception:
                            pass

                # 1. Synchronisation de l'AEC d'identité si le modèle actif a divergé
                if target_model != applied_model:
                    orch._mutate_context_identity(context, target_model, applied_model)
                    applied_model = target_model

                # --- [NOUVEAU] RÉSOLUTION DYNAMIQUE DES INSTRUCTIONS SYSTÈME ---
                sys_instr_raw = "\n".join([m.get("content") or "" for m in body.get("messages", []) if m.get("role") == "system"]) or "Le Modèle est ECHO."
                sys_instr_raw = load_assembled_system_prompt(fallback_raw=sys_instr_raw)
                resolved_sys = resolve_placeholders(sys_instr_raw, target_model, orch.model_origin)
                sys_instr = {"parts": [{"text": resolved_sys}]}

                gen_config = get_generation_config(
                    target_model,
                    override_thinking=ECHO_CHANNEL_THINKING_LEVEL if chan_ctx else None,
                    is_fallback_cascade=is_fallback_cascade,
                    include_thoughts=True,
                    thinking_policy=None if chan_ctx else user_valves.THINKING_POLICY,
                    turn_thinking_boost=(turn_thinking_boost and not bool(chan_ctx)),
                )
                if chan_ctx:
                    gen_config["maxOutputTokens"] = ECHO_CHANNEL_MAX_OUTPUT_TOKENS

                _tools_dict_for_packs = (
                    __tools__
                    if isinstance(__tools__, dict) and __tools__
                    else (_TOOLS_CACHE.get(chat_id) if chat_id else None)
                )
                _raw_active_packs = (
                    orch.user_data_manager.get_session_setting(
                        ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY
                    )
                    if getattr(orch, "user_data_manager", None)
                    else None
                )
                _active_packs = parse_active_tool_packs(_raw_active_packs)
                raw_tools = (
                    filter_tools_for_channel(body.get("tools"), chan_ctx)
                    if chan_ctx
                    else body.get("tools")
                )
                raw_tools = filter_tools_by_active_packs(
                    raw_tools, _tools_dict_for_packs, _active_packs
                )
                tools = convert_owui_tools(
                    raw_tools,
                    model_policy,
                    tools_dict=_tools_dict_for_packs,
                    active_packs=_active_packs,
                )

                # --- [NOUVEAU] INJECTION OUTIL CHANGEMENT COGNITIF (BIDIRECTIONNEL + BOOST THINKING) ---
                target_identity = get_model_identity(target_model)
                failed_identities = {get_model_identity(fm) for fm in failed_models_this_turn}
                loop_session_tokens = max(
                    init_session_tokens,
                    estimate_token_size(context) + int(cumulative_usage_stats.get("overhead_tokens") or 0),
                )
                menu_escalade = (
                    _filter_models_by_capacity(
                        [
                            m for m in allowed_for_policy
                            if m != target_identity and m not in failed_identities and _is_model_available(m)
                        ],
                        loop_session_tokens,
                    )
                    if is_auto else []
                )
                def _can_boost_model(m_key: str) -> bool:
                    try:
                        _, m_sp, _ = router.resolve_binding(
                            __user__["id"],
                            m_key,
                            chat_id=chat_id,
                            bindings_override=turn_user_bindings,
                            admin_config_override=turn_admin_cfg,
                            sealed_engine_id_override=_sealed_override,
                        )
                        if m_sp.thinking is not None:
                            return m_sp.thinking.can_auto_boost()
                    except Exception:
                        pass
                    return can_auto_boost_thinking(m_key)

                can_boost_current = is_thinking_auto and _can_boost_model(target_identity)
                can_boost_target = is_thinking_auto and any(
                    _can_boost_model(m) for m in menu_escalade
                )
                escalation_tool = build_adapt_cognition_decl(
                    menu_escalade,
                    can_boost_current=can_boost_current,
                    can_boost_target=can_boost_target,
                    include_thinking=True,
                )
                if escalation_tool is not None:
                    if not tools:
                        tools = [{"functionDeclarations": []}]
                    decl_key = "functionDeclarations" if "functionDeclarations" in tools[0] else "function_declarations"
                    tools[0][decl_key].append(escalation_tool)

                # 2. Vérification finale pré-vol du budget EXACT (AVANT drainage des directives AEC)
                real_overhead = estimate_token_size(sys_instr) + estimate_token_size(tools)
                preflight_max_tokens = ECHO_MAX_CONTEXT_SIZE
                preflight_model_id = target_model
                try:
                    _, _pf_spec, _ = router.resolve_binding(
                        __user__["id"],
                        target_model,
                        chat_id=chat_id,
                        bindings_override=turn_user_bindings,
                        admin_config_override=turn_admin_cfg,
                        sealed_engine_id_override=_sealed_override,
                    )
                    preflight_max_tokens = _pf_spec.max_input_tokens or ECHO_MAX_CONTEXT_SIZE
                    preflight_model_id = _pf_spec.id or target_model
                except Exception:
                    pass
                _ckpt_prefix_len = int(body.get("_echo_ckpt_prefix_len") or 0)
                try:
                    await _enforce_context_budget(
                        context,
                        overhead_tokens=real_overhead,
                        max_tokens=preflight_max_tokens,
                        logical_key=target_model,
                        model_id=preflight_model_id,
                        ckpt_prefix_len=_ckpt_prefix_len,
                        events=events,
                        lang=lang,
                    )
                except ContextWindowExceededError as ctx_err:
                    turn_status = "error"
                    await events.toast(
                        echo_i18n.t(
                            "echo.pipe.context_exceeded_refused_toast",
                            lang,
                            current=ctx_err.estimated_tokens,
                            limit=ctx_err.max_input_tokens,
                            model=ctx_err.model_id,
                        ),
                        "error",
                        "ECHO",
                    )
                    yield echo_i18n.t(
                        "echo.pipe.context_exceeded_refused_msg",
                        lang,
                        current=ctx_err.estimated_tokens,
                        limit=ctx_err.max_input_tokens,
                        model=ctx_err.model_id,
                    )
                    return

                # 3. Drainage des directives et événements système en attente (uniquement si budget validé)
                from echo_aec import EchoAEC
                aec_directive_xml, drained_raw = EchoAEC.drain_pending_directives(orch.user_data_manager.state_manager)
                if aec_directive_xml:
                    directive_part = [{"text": aec_directive_xml}]
                    directive_msg = {"role": "user", "parts": directive_part}
                    context.append(directive_msg)
                    cascade_history.append(directive_msg)
                    try:
                        await _enforce_context_budget(
                            context,
                            overhead_tokens=real_overhead,
                            max_tokens=preflight_max_tokens,
                            logical_key=target_model,
                            model_id=preflight_model_id,
                            ckpt_prefix_len=_ckpt_prefix_len,
                            events=events,
                            lang=lang,
                        )
                    except ContextWindowExceededError as ctx_err:
                        turn_status = "error"
                        await events.toast(
                            echo_i18n.t(
                                "echo.pipe.context_exceeded_refused_toast",
                                lang,
                                current=ctx_err.estimated_tokens,
                                limit=ctx_err.max_input_tokens,
                                model=ctx_err.model_id,
                            ),
                            "error",
                            "ECHO",
                        )
                        yield echo_i18n.t(
                            "echo.pipe.context_exceeded_refused_msg",
                            lang,
                            current=ctx_err.estimated_tokens,
                            limit=ctx_err.max_input_tokens,
                            model=ctx_err.model_id,
                        )
                        return

                cumulative_usage_stats["overhead_tokens"] = real_overhead

                payload = {
                    "contents": context,
                    "systemInstruction": sys_instr,
                    "generationConfig": gen_config
                }

                if tools:
                    payload["tools"] = tools
                    payload["tool_config"] = {"functionCallingConfig": {"mode": "AUTO"}}

                enforce_lowest_tier_whitelist = bool(
                    is_auto
                    and raw_tools
                    and menu_escalade
                    and not is_fallback_cascade
                    and allowed_for_policy
                    and target_identity == allowed_for_policy[0]
                    and lowest_tier_guard_strikes < 2
                    and cascade_attempt < max_cascade_attempts
                )

                if orch.logger:
                    orch.logger.log("google_request", payload, metadata={"cascade_attempt": cascade_attempt, "model": target_model})
                proc = StreamProcessor(
                    orch.user_data_manager,
                    chat_id,
                    events,
                    logger=orch.logger,
                    lang=lang,
                    allowed_tools_whitelist=(
                        ECHO_LOWEST_TIER_ALLOWED_TOOLS if enforce_lowest_tier_whitelist else None
                    ),
                )

                def _on_stream_retry() -> None:
                    nonlocal needs_reasoning_sep
                    proc.reset()
                    needs_reasoning_sep = reasoning_open_in_stream

                is_channel_turn = bool(chan_ctx)
                if _is_stream_mocked:
                    stream_kwargs: Dict[str, Any] = {
                        "target_model": target_model,
                        "payload": payload,
                        "user_id": __user__["id"],
                        "events": events,
                        "chat_id": chat_id,
                        "enable_paid_credits": bool(user_valves._legacy_paid_credits),
                    }
                    try:
                        stream_sig = inspect.signature(EchoGeminiClient.stream)
                        has_var_kw = any(
                            p.kind == inspect.Parameter.VAR_KEYWORD
                            for p in stream_sig.parameters.values()
                        )
                        if "lang" in stream_sig.parameters or has_var_kw:
                            stream_kwargs["lang"] = lang
                        if "on_retry" in stream_sig.parameters or has_var_kw:
                            stream_kwargs["on_retry"] = _on_stream_retry
                        if "is_committed" in stream_sig.parameters or has_var_kw:
                            stream_kwargs["is_committed"] = lambda: bool(proc.accumulated_text)
                    except (TypeError, ValueError):
                        pass
                    stream_iter = EchoGeminiClient.stream(**stream_kwargs)
                else:
                    stream_iter = router.stream(
                        __user__["id"],
                        target_model,
                        payload,
                        chat_id=chat_id,
                        lane=LANE_INTERACTIVE,
                        service_tier=user_valves._legacy_api_priority,
                        requested_thinking=(ECHO_CHANNEL_THINKING_LEVEL if is_channel_turn else None),
                        thinking_policy=(None if is_channel_turn else user_valves.THINKING_POLICY),
                        turn_boost=(turn_thinking_boost and not is_channel_turn),
                        is_fallback=is_fallback_cascade,
                        requested_max_output=(ECHO_CHANNEL_MAX_OUTPUT_TOKENS if is_channel_turn else None),
                        lang=lang,
                        on_retry=_on_stream_retry,
                        is_committed=lambda: bool(proc.accumulated_text),
                    )

                try:
                    # Appel au client factorisé (Agnostique)
                    async for chunk in proc.consume(stream_iter):
                        # On ne yield le texte que si aucune escalade n'est en cours (Gateway Pattern)
                        if isinstance(chunk, dict):
                            choices = chunk.get("choices")
                            delta = (
                                choices[0].get("delta")
                                if isinstance(choices, list) and choices and isinstance(choices[0], dict)
                                else None
                            )
                            if isinstance(delta, dict) and delta.get("reasoning_content"):
                                if needs_reasoning_sep:
                                    yield {"choices": [{"index": 0, "delta": {"reasoning_content": "\n\n---\n\n"}}]}
                                    needs_reasoning_sep = False
                                reasoning_open_in_stream = True
                            yield chunk
                        elif not proc.escalation_requested:
                            if chunk:
                                reasoning_open_in_stream = False
                                needs_reasoning_sep = False
                            yield chunk
                except Exception as e:
                    log.error(f"[PipeEngine] Erreur API lors de l'appel Gemini: {e}")
                    if isinstance(e, ContextWindowExceededError):
                        turn_status = "error"
                        await events.toast(
                            echo_i18n.t(
                                "echo.pipe.context_exceeded_refused_toast",
                                lang,
                                current=e.estimated_tokens,
                                limit=e.max_input_tokens,
                                model=e.model_id,
                            ),
                            "error",
                            "ECHO",
                        )
                        yield echo_i18n.t(
                            "echo.pipe.context_exceeded_refused_msg",
                            lang,
                            current=e.estimated_tokens,
                            limit=e.max_input_tokens,
                            model=e.model_id,
                        )
                        return
                    # Payload rejeté (400) : le contexte est invalide pour TOUS les modèles.
                    # Une cascade ne peut pas corriger l'erreur et masquerait la cause réelle.
                    if isinstance(e, FatalAPIError):
                        turn_status = "error"
                        yield echo_i18n.t(
                            "echo.pipe.fatal_api_400", lang, error=str(e)
                        )
                        break
                    if isinstance(e, httpx.HTTPStatusError) and e.response is not None and e.response.status_code in (401, 403):
                        turn_status = "error"
                        yield echo_i18n.t(
                            "echo.pipe.auth_api_error", lang, error=str(e)
                        )
                        break
                    # GESTION DES ÉCHECS TECHNIQUES — CASCADE DESCENDANTE
                    if is_auto and cascade_attempt < max_cascade_attempts:
                        cascade_order = get_descending_cascade(target_model, include_start=False)
                        if cascade_order:
                            prev_model = target_model
                            target_model = cascade_order[0]
                            failed_models_this_turn.add(prev_model)
                            is_fallback_cascade = True
                            try:
                                from echo_telemetry import record_telemetry_event
                                record_telemetry_event(
                                    kind="cognitive_cascade",
                                    engine_id=current_engine_id or "",
                                    model_id=target_model or "",
                                    thinking_level=(
                                        ECHO_CHANNEL_THINKING_LEVEL
                                        if chan_ctx
                                        else ("boost" if turn_thinking_boost else str(user_valves.THINKING_POLICY or ""))
                                    ),
                                    chat_id=chat_id or "",
                                    user_id=(__user__ or {}).get("id", ""),
                                    trace_id=turn_trace_id,
                                    span_id=turn_span_id,
                                    status="ok",
                                )
                            except Exception:
                                pass

                            await events.status(
                                echo_i18n.t(
                                    "echo.pipe.cascade_status",
                                    lang,
                                    prev_model=prev_model,
                                    target_model=target_model,
                                )
                            )
                            await events.toast(
                                echo_i18n.t(
                                    "echo.pipe.cascade_toast",
                                    lang,
                                    prev_model=prev_model,
                                    target_model=target_model,
                                    error=str(e)[:80],
                                ),
                                "warning",
                            )

                            # Inscription de la directive épurée (drainée au début du tour suivant)
                            from echo_aec import EchoAEC
                            err_summary = str(e)[:60]
                            msg_directive = f"Le modèle {prev_model} est indisponible ({err_summary}). Repli forcé vers {target_model}."
                            EchoAEC.record_event(
                                state_manager=orch.user_data_manager.state_manager,
                                event_name=f"cascade_{prev_model}_to_{target_model}",
                                summary=msg_directive,
                                resource_type="aec_directive"
                            )
                        else:
                            # Plus de modèle inférieur → échec terminal
                            turn_status = "error"
                            resume_time = datetime.now().astimezone() + timedelta(minutes=ECHO_ENDPOINT_LOCK_TIMEOUT_MIN)
                            time_str = resume_time.strftime("%H:%M:%S")
                            yield echo_i18n.t(
                                "echo.pipe.cascade_exhausted",
                                lang,
                                minutes=ECHO_ENDPOINT_LOCK_TIMEOUT_MIN,
                                time_str=time_str,
                                error=str(e),
                            )
                            break
                        continue
                    else:
                        turn_status = "error"
                        yield echo_i18n.t(
                            "echo.pipe.api_critical_error", lang, error=str(e)
                        )
                        break

                # --- [NOUVEAU] ACCUMULATION DES TOKENS (SOUVERAINETÉ) ---
                if proc.usage_stats:
                    # Sanctuarisation du promptTokenCount conversationnel initial :
                    # Ne pas écraser avec le prompt temporaire gonflé des cascades cognitives internes (relais, schémas).
                    if cumulative_usage_stats["promptTokenCount"] == 0:
                        cumulative_usage_stats["promptTokenCount"] = proc.usage_stats.get("promptTokenCount", 0)
                    cumulative_usage_stats["cachedContentTokenCount"] = proc.usage_stats.get("cachedContentTokenCount", cumulative_usage_stats["cachedContentTokenCount"])
                    cumulative_usage_stats["candidatesTokenCount"] += proc.usage_stats.get("candidatesTokenCount", 0)
                    cumulative_usage_stats["thoughtsTokenCount"] += int(proc.usage_stats.get("thoughtsTokenCount", 0) or 0)
                    cumulative_usage_stats["totalTokenCount"] = (
                        cumulative_usage_stats["promptTokenCount"]
                        + cumulative_usage_stats["candidatesTokenCount"]
                    )

                # --- [NOUVEAU] GESTION DE LA CASCADE ---
                if (is_auto or is_thinking_auto) and proc.escalation_requested:
                    req = proc.escalation_requested
                    target_req = req.get("target_model")
                    raw_thinking = req.get("thinking")
                    thinking_req = str(raw_thinking).strip().lower() if raw_thinking is not None else "default"

                    def _append_ncl_error(
                        error_code: str,
                        text_msg: str,
                        model_requested: Optional[str] = None,
                        warning: Optional[str] = None,
                    ) -> None:
                        sys_tc_id = f"echo-sys-{secrets.token_hex(4)}"
                        err_status: Dict[str, Any] = {
                            "status": "error",
                            "error_code": error_code,
                            "model_used": target_model,
                        }
                        if model_requested is not None:
                            err_status["model_requested"] = model_requested
                        if warning is not None:
                            err_status["warning"] = warning
                        wrapped = wrap_tool_output(text=text_msg, status=err_status, skip_truncation=True)
                        err_cont = current_engine.extract_stream_turn_continuity(proc.raw_stream_parts)
                        err_parts = current_engine.hydrate_turn_continuity(
                            [{"functionCall": {"name": ECHO_COGNITIVE_TOOL_NAME, "args": req, "id": sys_tc_id}}],
                            err_cont,
                        )
                        context.append({
                            "role": "model",
                            "parts": err_parts,
                        })
                        context.append({
                            "role": "user",
                            "parts": list(unbox_tool_output(
                                ECHO_COGNITIVE_TOOL_NAME,
                                wrapped,
                                model_id=target_model,
                                model_origin=orch.model_origin,
                                call_id=sys_tc_id,
                            )),
                        })

                    if thinking_req not in ("default", "boost"):
                        _append_ncl_error(
                            "invalid_thinking",
                            f"ERREUR : Effort '{raw_thinking}' inconnu. Choisir 'default' ou 'boost'.",
                        )
                        continue

                    if thinking_req == "boost" and not is_thinking_auto:
                        _append_ncl_error(
                            "boost_unavailable",
                            f"Boost Thinking indisponible (politique active : {user_valves.THINKING_POLICY}). Le Modèle DOIT traiter la requête avec {target_model}.",
                        )
                        continue

                    if not target_req or not str(target_req).strip():
                        new_target = target_model
                        effective_target_req = target_model
                    else:
                        # Mapping explicite pour gérer la montée ET la redescente
                        new_target = get_model_identity(target_req)
                        effective_target_req = target_req

                        if not new_target or new_target == "UNKNOWN":
                            valid_choices = ", ".join(allowed_for_policy)
                            _append_ncl_error(
                                "unknown_model",
                                f"ERREUR : Niveau '{target_req}' inconnu. Le Modèle DOIT choisir parmi {valid_choices}.",
                                model_requested=str(target_req),
                            )
                            continue

                        if not is_auto and new_target != target_model:
                            await events.status(
                                echo_i18n.t(
                                    "echo.pipe.transfer_refused_manual",
                                    lang,
                                    model=new_target,
                                )
                            )
                            _append_ncl_error(
                                "manual_mode_locked",
                                f"Mode MANUAL actif sur {target_model} : changement de modèle refusé.",
                                model_requested=str(target_req),
                                warning="Mode MANUAL",
                            )
                            continue

                        # Vérification des droits (Valve)
                        if new_target not in allowed_for_policy:
                            await events.status(
                                echo_i18n.t(
                                    "echo.pipe.transfer_refused_ceiling",
                                    lang,
                                    model=new_target,
                                    ceiling=selected_model,
                                )
                            )
                            _append_ncl_error(
                                "model_unavailable_policy",
                                f"Transfert vers {target_req} refusé. Le Modèle DOIT traiter la requête avec {target_model}.",
                                model_requested=str(target_req),
                                warning=f"{target_req} unavailable (policy)",
                            )
                            continue  # On reboucle avec le MÊME target_model

                        # Garde capacitaire AUTO : interdit toute redescente vers un palier trop petit.
                        if is_auto and new_target != target_model and new_target not in _filter_models_by_capacity(allowed_for_policy, loop_session_tokens):
                            _append_ncl_error(
                                "model_unavailable_capacity",
                                f"Transfert vers {target_req} refusé (fenêtre de contexte insuffisante pour {loop_session_tokens} tokens). Le Modèle DOIT poursuivre avec {target_model}.",
                                model_requested=str(target_req),
                                warning=f"{target_req} capacity exceeded",
                            )
                            continue

                        if new_target != target_model and not _is_model_available(new_target):
                            _append_ncl_error(
                                "model_unavailable",
                                f"Transfert vers {target_req} refusé (palier non configuré ou identifiants indisponibles). Le Modèle DOIT poursuivre avec {target_model}.",
                                model_requested=str(target_req),
                                warning=f"{target_req} unavailable",
                            )
                            continue

                    new_boost = bool(thinking_req == "boost" and is_thinking_auto and can_auto_boost_thinking(new_target))

                    if new_target == target_model and (new_boost == turn_thinking_boost or not new_boost):
                        is_boost_at_max = bool(
                            thinking_req == "boost" and not can_auto_boost_thinking(target_model)
                        )
                        is_manual_downscale = bool(turn_thinking_boost and not new_boost)
                        if is_boost_at_max:
                            await events.status(
                                echo_i18n.t(
                                    "echo.pipe.self_transfer_cancelled",
                                    lang,
                                    model=effective_target_req,
                                )
                            )
                            _append_ncl_error(
                                "boost_at_max",
                                f"ERREUR : {target_model} fonctionne déjà à son effort de réflexion maximal. Le Modèle DOIT spécifier un target_model supérieur ou poursuivre sa tâche.",
                                model_requested=effective_target_req,
                                warning="Effort déjà maximal",
                            )
                            continue
                        await events.status(
                            echo_i18n.t(
                                "echo.pipe.downscale_refused",
                                lang,
                                model=target_model,
                            )
                            if is_manual_downscale
                            else echo_i18n.t(
                                "echo.pipe.self_transfer_cancelled",
                                lang,
                                model=effective_target_req,
                            )
                        )
                        err_msg = (
                            f"ERREUR : Le retour au niveau nominal sur {target_model} est automatique au tour Utilisateur suivant. Le Modèle DOIT poursuivre sa tâche sans appeler `{ECHO_COGNITIVE_TOOL_NAME}`."
                            if is_manual_downscale else
                            f"ERREUR : Le système est déjà sur {target_model} au même niveau d'effort. Le Modèle DOIT poursuivre sa tâche."
                        )
                        _append_ncl_error(
                            "manual_downscale_forbidden" if is_manual_downscale else "already_at_target",
                            err_msg,
                            model_requested=effective_target_req,
                            warning="Déjà au niveau demandé",
                        )
                        continue

                    is_same_model = (new_target == target_model)
                    if is_same_model:
                        await events.status(
                            echo_i18n.t(
                                "echo.pipe.instant_boost_thinking",
                                lang,
                                display=_get_ui_display(new_target, boost=new_boost),
                            )
                        )
                    else:
                        await events.status(
                            echo_i18n.t(
                                "echo.pipe.cognitive_transfer",
                                lang,
                                display=_get_ui_display(new_target, boost=new_boost),
                            )
                        )

                    stream_cont = current_engine.extract_stream_turn_continuity(proc.raw_stream_parts)
                    if stream_cont:
                        orch.user_data_manager.save_tool_call(
                            f"esc-{secrets.token_hex(4)}",
                            ECHO_COGNITIVE_TOOL_NAME,
                            req,
                            message_id=suture_msg_id,
                            continuity_state=stream_cont,
                        )

                    plan_md = req.get("transition_plan", "Exécution du relais.")

                    if not is_same_model:
                        # 1. Mutation Chirurgicale de l'identité dans le contexte (uniquement si changement de modèle)
                        orch._mutate_context_identity(context, new_target, target_model)
                        # Mise à jour du Verrou de Tour : l'ancien modèle devient l'origine scellée pour la suite du tour
                        orch.user_data_manager.state_manager.save_session_setting("turn_origin_model", target_model)

                    # 2. Suture Sémantique (Relais Protocolé avec réinjection signée du texte précédent)
                    model_parts = []
                    if proc.accumulated_text:
                        model_parts.append({"text": proc.accumulated_text})

                    sys_tc_id = f"echo-sys-{secrets.token_hex(4)}"
                    model_parts.append({"functionCall": {"name": ECHO_COGNITIVE_TOOL_NAME, "args": req, "id": sys_tc_id}})

                    # Récupération des appels parallèles orphelins
                    if proc.accumulated_calls:
                        for c in proc.accumulated_calls:
                            call_part = {"name": c["name"], "args": c["args"]}
                            if "id" in c:
                                call_part["id"] = c["id"]
                            model_parts.append({"functionCall": call_part})

                    model_parts = current_engine.hydrate_turn_continuity(model_parts, stream_cont)

                    # [NOUVEAU] INDEXATION INTERMÉDIAIRE (SUTURE)
                    model_msg = {"role": "model", "parts": model_parts}
                    cascade_history.append(model_msg)

                    # Structure status alignée sur wrap_tool_output + unbox_tool_output
                    escalation_status = {
                        "status": "success",
                        "model_requested": effective_target_req,
                        "model_used": new_target,
                        "thinking": "boost" if new_boost else "default",
                        "plan": plan_md,
                    }
                    if is_same_model:
                        msg = f"Boost Thinking activé sur {new_target} pour ce tour."
                    elif new_boost:
                        msg = f"Transfert effectué vers {new_target} (avec Boost Thinking)."
                    elif thinking_req == "boost":
                        msg = f"Transfert effectué vers {new_target} (effort déjà maximal ; boost sans effet)."
                    else:
                        msg = f"Transfert effectué vers {new_target}."
                    if proc.accumulated_text and proc.accumulated_text.strip():
                        msg += (
                            " Le préambule textuel précédent a déjà été affiché à l'Utilisateur : "
                            "Le Modèle DOIT poursuivre directement le traitement de la requête sans répéter les salutations ni l'annonce de transition."
                        )
                    user_resp_parts = list(unbox_tool_output(
                        ECHO_COGNITIVE_TOOL_NAME,
                        wrap_tool_output(text=msg, status=escalation_status, skip_truncation=True),
                        model_id=new_target,
                        model_origin=target_model,
                        call_id=sys_tc_id,
                    ))

                    # Annulation formelle des appels parallèles orphelins pour préserver le schéma strict
                    if proc.accumulated_calls:
                        for c in proc.accumulated_calls:
                            user_resp_parts.extend(unbox_tool_output(
                                c["name"],
                                wrap_tool_output(
                                    text="Exécution annulée (Adaptation cognitive prioritaire). Le Modèle DOIT relancer cet outil.",
                                    status={"status": "error", "error_code": "cognitive_transition_priority"},
                                    skip_truncation=True,
                                ),
                                model_id=new_target,
                                model_origin=target_model,
                                call_id=c.get("id"),
                            ))

                    user_msg = {"role": "user", "parts": user_resp_parts}
                    cascade_history.append(user_msg)

                    context.append(model_msg)
                    context.append(user_msg)

                    target_model = new_target
                    orch.user_data_manager.save_session_setting("last_model_id", target_model)
                    applied_model = new_target
                    is_fallback_cascade = False
                    turn_thinking_boost = new_boost
                    orch.user_data_manager.state_manager.save_session_setting("turn_thinking_boost", "1" if new_boost else "0")
                    try:
                        from echo_telemetry import record_telemetry_event
                        _next_eid = current_engine_id
                        try:
                            _ne, _, _ = router.resolve_binding(
                                __user__["id"], new_target, chat_id=chat_id,
                                bindings_override=turn_user_bindings,
                                admin_config_override=turn_admin_cfg,
                                sealed_engine_id_override=_sealed_override,
                            )
                            _next_eid = _ne.spec.engine_id
                        except Exception:
                            pass
                        record_telemetry_event(
                            kind="cognitive_cascade",
                            engine_id=_next_eid or "",
                            model_id=new_target or "",
                            thinking_level="boost" if new_boost else str(user_valves.THINKING_POLICY or ""),
                            chat_id=chat_id or "",
                            user_id=(__user__ or {}).get("id", ""),
                            trace_id=turn_trace_id,
                            span_id=turn_span_id,
                            status="ok",
                        )
                    except Exception:
                        pass
                    continue
                elif proc.disallowed_tool_calls and menu_escalade:
                    lowest_tier_guard_strikes += 1
                    cascade_attempt = max(0, cascade_attempt - 1)
                    stream_cont = current_engine.extract_stream_turn_continuity(proc.raw_stream_parts)
                    blocked_names = ", ".join(
                        dict.fromkeys(c["name"] for c in proc.disallowed_tool_calls)
                    )
                    model_parts = []
                    if proc.accumulated_text:
                        model_parts.append({"text": proc.accumulated_text})
                    for c in proc.accumulated_calls:
                        call_part = {"name": c["name"], "args": c["args"]}
                        if "id" in c:
                            call_part["id"] = c["id"]
                        model_parts.append({"functionCall": call_part})
                    model_parts = current_engine.hydrate_turn_continuity(model_parts, stream_cont)
                    model_msg = {"role": "model", "parts": model_parts}
                    cascade_history.append(model_msg)

                    preamble_notice = (
                        " Le préambule textuel précédent a déjà été affiché à l'Utilisateur : "
                        "Le Modèle DOIT poursuivre directement sans répéter les salutations ni l'annonce."
                        if (proc.accumulated_text and proc.accumulated_text.strip())
                        else ""
                    )

                    if lowest_tier_guard_strikes == 1:
                        await events.status(
                            echo_i18n.t(
                                "echo.pipe.model_alignment_status",
                                lang,
                                reminder_id="pcd_escalation",
                            ),
                            done=True,
                        )
                        user_resp_parts = []
                        for c in proc.accumulated_calls:
                            user_resp_parts.extend(unbox_tool_output(
                                c["name"],
                                wrap_tool_output(
                                    text=(
                                        f"Exécution bloquée sur {target_model} : usage d'outils hors périmètre réflexe ({blocked_names}). "
                                        f"Le Modèle DOIT appeler `{ECHO_COGNITIVE_TOOL_NAME}` pour passer sur un niveau cognitif supérieur."
                                    ),
                                    status={"status": "error", "error_code": "cognitive_escalation_required"},
                                    skip_truncation=True,
                                ),
                                model_id=target_model,
                                model_origin=orch.model_origin,
                                call_id=c.get("id"),
                            ))
                        aec_txt = (
                            f"Usage d'outils en cours ({blocked_names}) hors périmètre réflexe : "
                            f"le Modèle DOIT passer sur un niveau cognitif supérieur. "
                            f"Le Modèle DOIT appliquer le PCD via `{ECHO_COGNITIVE_TOOL_NAME}`.{preamble_notice}"
                        )
                        user_resp_parts.append({
                            "text": f'<artifact id="AEC_directive" source="Système">\n{aec_txt}\n</artifact>'
                        })
                        user_msg = {"role": "user", "parts": user_resp_parts}
                        cascade_history.append(user_msg)
                        context.append(model_msg)
                        context.append(user_msg)
                        proc.accumulated_calls.clear()
                        continue

                    # Strike >= 2 (récidive) : Transition synthétique vers le premier palier supérieur disponible
                    new_target = menu_escalade[0]
                    prev_target = target_model
                    await events.status(
                        echo_i18n.t(
                            "echo.pipe.cognitive_transfer",
                            lang,
                            display=_get_ui_display(new_target, boost=turn_thinking_boost),
                        )
                    )
                    orch._mutate_context_identity(context, new_target, prev_target)
                    orch.user_data_manager.state_manager.save_session_setting("turn_origin_model", prev_target)

                    user_resp_parts = []
                    for c in proc.accumulated_calls:
                        user_resp_parts.extend(unbox_tool_output(
                            c["name"],
                            wrap_tool_output(
                                text="Exécution annulée (Adaptation cognitive prioritaire). Le Modèle DOIT relancer cet outil.",
                                status={"status": "error", "error_code": "cognitive_transition_priority"},
                                skip_truncation=True,
                            ),
                            model_id=new_target,
                            model_origin=prev_target,
                            call_id=c.get("id"),
                        ))
                    aec_synth = (
                        f"Escalade cognitive automatique effectuée de {prev_target} vers {new_target} "
                        f"(application du PCD suite à l'appel d'outils hors périmètre réflexe : {blocked_names}). "
                        f"Les appels d'outils précédents ont été annulés : le Modèle DOIT reprendre directement la requête "
                        f"et relancer les outils nécessaires.{preamble_notice}"
                    )
                    user_resp_parts.append({
                        "text": f'<artifact id="AEC_directive" source="Système">\n{aec_synth}\n</artifact>'
                    })
                    user_msg = {"role": "user", "parts": user_resp_parts}
                    cascade_history.append(user_msg)
                    context.append(model_msg)
                    context.append(user_msg)
                    proc.accumulated_calls.clear()

                    target_model = new_target
                    orch.user_data_manager.save_session_setting("last_model_id", target_model)
                    applied_model = new_target
                    is_fallback_cascade = False
                    try:
                        from echo_telemetry import record_telemetry_event
                        _next_eid = current_engine_id
                        try:
                            _ne, _, _ = router.resolve_binding(
                                __user__["id"], new_target, chat_id=chat_id,
                                bindings_override=turn_user_bindings,
                                admin_config_override=turn_admin_cfg,
                                sealed_engine_id_override=_sealed_override,
                            )
                            _next_eid = _ne.spec.engine_id
                        except Exception:
                            pass
                        record_telemetry_event(
                            kind="cognitive_cascade",
                            engine_id=_next_eid or "",
                            model_id=new_target or "",
                            thinking_level="boost" if turn_thinking_boost else str(user_valves.THINKING_POLICY or ""),
                            chat_id=chat_id or "",
                            user_id=(__user__ or {}).get("id", ""),
                            trace_id=turn_trace_id,
                            span_id=turn_span_id,
                            status="ok",
                        )
                    except Exception:
                        pass
                    continue
                else:
                    # [NOUVEAU] INDEXATION FINALE (SUTURE)
                    orch.user_data_manager.save_session_setting("last_model_id", target_model)
                    stream_cont = current_engine.extract_stream_turn_continuity(proc.raw_stream_parts)
                    model_parts = []
                    if proc.accumulated_text:
                        model_parts.append({"text": proc.accumulated_text})
                    if proc.accumulated_calls:
                        for c in proc.accumulated_calls:
                            call_part = {"name": c["name"], "args": c["args"]}
                            if "id" in c:
                                call_part["id"] = c["id"]
                            model_parts.append({"functionCall": call_part})

                    if model_parts:
                        model_parts = current_engine.hydrate_turn_continuity(model_parts, stream_cont)
                        model_msg = {"role": "model", "parts": model_parts}
                        cascade_history.append(model_msg)

                    # [NOUVEAU] GESTION DE L'AUTO-CONTINUE (MAX_TOKENS)
                    # Mécanisme de relance encapsulée empêchant l'arrêt prématuré de la génération (actif uniquement en mode 0 = Auto).
                    if (
                        proc.last_finish_reason == "MAX_TOKENS"
                        and is_auto_max_output
                        and model_parts
                        and auto_continue_attempts < max_auto_continue
                    ):
                        auto_continue_attempts += 1
                        if proc.is_generating_tool or proc.tool_call_truncated:
                            # Cas 1 : L'interruption a eu lieu durant la structuration JSON d'un appel de fonction.
                            # Le payload partiel est rejeté par le StreamProcessor. On injecte une directive punitive pour forcer la concision.
                            await events.status(
                                echo_i18n.t(
                                    "echo.pipe.tool_truncated_status", lang
                                )
                            )
                            await events.toast(
                                echo_i18n.t(
                                    "echo.pipe.tool_truncated_toast", lang
                                ),
                                "warning",
                            )
                            texte_outil = "Erreur : L'appel d'outil précédent a échoué car les arguments étaient trop volumineux (limite MAX_TOKENS atteinte). Le Modèle DOIT relancer l'outil avec des paramètres strictement plus concis ou expliquer la situation."
                            xml_outil = f'<artifact id="AEC_directive" source="Système">\\n{texte_outil}\\n</artifact>'
                            user_resp_parts = [{"text": xml_outil}]
                        else:
                            # Cas 2 : L'interruption a eu lieu sur du texte brut.
                            # Le texte existant a déjà été indexé. On injecte une directive de continuation pure.
                            await events.status(
                                echo_i18n.t(
                                    "echo.pipe.auto_continue_status", lang
                                )
                            )
                            await events.toast(
                                echo_i18n.t(
                                    "echo.pipe.auto_continue_toast", lang
                                ),
                                "info",
                            )
                            texte_gene = "Erreur : La génération a été interrompue car la limite de tokens (MAX_TOKENS) a été atteinte. Le Modèle DOIT poursuivre la génération du texte à partir du point de troncature exact, sans introduction."
                            xml_gene = f'<artifact id="AEC_directive" source="Système">\\n{texte_gene}\\n</artifact>'
                            user_resp_parts = [{"text": xml_gene}]

                        # Suture sémantique de l'événement système pour maintenir l'invariant cognitif bit-perfect
                        user_msg = {"role": "user", "parts": user_resp_parts}
                        cascade_history.append(user_msg)

                        # Mise à jour du contexte pour la boucle suivante
                        context.append(model_msg)
                        context.append(user_msg)
                        continue

                    if proc.last_finish_reason == "MAX_TOKENS":
                        if not model_parts:
                            await events.toast(
                                echo_i18n.t("echo.pipe.max_output_exhausted_toast", lang),
                                "warning",
                            )
                            yield echo_i18n.t("echo.pipe.max_output_exhausted_yield", lang)
                        elif proc.tool_call_truncated:
                            await events.toast(
                                echo_i18n.t("echo.pipe.max_output_exhausted_toast", lang),
                                "warning",
                            )

                    # Pas d'escalade demandée, on sort de la boucle de cascade
                    break

            # --- SCELLEMENT FINAL (SUTURE DÉFINITIVE) ---

            if chat_id:
                meta = {**(__metadata__ or {}), **body.get("metadata", {})}

                # 1. Scellement message Utilisateur (Le Draft complet)
                user_updated_at = meta.get("_echo_user_msg_updated_at")
                user_draft = meta.get("_echo_user_parts_draft")
                user_parent_id = (
                    meta.get("_echo_user_msg_parent_id")
                    or (body["messages"][-1].get("parentId") if body.get("messages") else None)
                    or (body["messages"][-1].get("parent_id") if body.get("messages") else None)
                )
                if user_msg_id and user_draft and not is_tool_continuation and not (proc.prompt_blocked and not cascade_history):
                    user_text = body['messages'][-1].get('content') or ""
                    full_user_parts = ensure_gemini_parts(user_draft, target_model, orch.model_origin)
                    # Guard : si content est une liste (multipart OWUI), le texte est déjà dans user_draft.
                    # Sans ce guard, la liste entière serait passée à resolve_placeholders, corrompant le shadow.
                    has_req_tag = any(
                        isinstance(p, dict) and "<REQUETE_UTILISATEUR>" in str(p.get("text", ""))
                        for p in full_user_parts
                    )
                    if isinstance(user_text, str) and user_text.strip() and not has_req_tag:
                        full_user_parts.append({"text": resolve_placeholders(user_text, target_model, orch.model_origin)})
                    orch.user_data_manager.save_shadow(
                        user_msg_id,
                        user_updated_at,
                        full_user_parts,
                        chat_id,
                        "user",
                        parent_id=user_parent_id,
                    )

                # 2. Scellement du Registre Unifié et Rangement
                files_to_seal = meta.get("_echo_files_to_seal", [])
                for f in files_to_seal:
                    if f.get("status") == "success":
                        content_to_save = None
                        if f.get("type") == FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"]:
                            content_to_save = f.get("content")
                        elif f.get("type") == FILE_INGESTION_STATUS["PUT_IN_CONTEXT"] and f.get("sub_type") == "text":
                            content_to_save = f.get("content")
                        # Résolution du resource_type depuis le MIME et le type de traitement
                        mime = f.get('mime', '')
                        if f.get('sub_type') == 'text' or 'text/' in mime or 'json' in mime:
                            res_type = 'codex'
                        elif f.get('type') == 'indexed':
                            res_type = 'binary'
                        else:
                            res_type = 'media'
                        orch.user_data_manager.state_manager.save_resource(
                            id=f['fid'], name=f['name'], resource_type=res_type,
                            status=f['type'], mime=f['mime'], summary=content_to_save,
                            storage_path=f.get('storage_path'), git_tracked=(res_type == 'codex'),
                            message_id=user_msg_id
                        )
                        # Déplacement dans le Vault uniquement pour les non-Codex
                        if res_type != 'codex':
                            orch.user_data_manager.state_manager.move_to_vault(f['fid'], f['name'])

                        # Synchronisation dans le registre global (identity.db) pour réutilisation inter-chats
                        if not chan_ctx:
                            try:
                                uid = orch.user_data_manager.identity_manager.user_id
                                global_storage_path = resolve_upload_file_path(uid, f['fid'], chat_id=None) or f.get('storage_path')
                                global_summary = content_to_save if f.get("type") == FILE_INGESTION_STATUS["VECTORIZED_SUM_UP"] else None
                                orch.user_data_manager.identity_manager.save_resource(
                                    id=f['fid'],
                                    name=f['name'],
                                    resource_type=res_type,
                                    status=f['type'],
                                    mime=f['mime'],
                                    summary=global_summary,
                                    storage_path=global_storage_path,
                                    git_tracked=False,
                                    message_id=user_msg_id,
                                )
                            except Exception as g_exc:
                                log.warning(f"[ECHO-ORCHESTRATOR] Erreur sync registre global pour {f.get('fid')}: {g_exc}")

                # 3. Scellement Ombre de l'Assistant
                in_flight_prefix = body.get("_echo_in_flight_asst_prefix") or []
                current_step_msgs = proc._filter_cascade_for_shadow(cascade_history) if cascade_history else []
                full_asst_shadow = list(in_flight_prefix) + list(current_step_msgs)
                if asst_msg_id and full_asst_shadow:
                    asst_parent_id = user_msg_id or next(
                        (
                            m.get("id")
                            for m in reversed(body.get("messages") or [])
                            if isinstance(m, dict) and EchoCompactionEngine.is_real_user_turn(m) and m.get("id")
                        ),
                        None,
                    )
                    orch.user_data_manager.save_shadow(
                        asst_msg_id,
                        int(time.time()),
                        full_asst_shadow,
                        chat_id,
                        "assistant",
                        model_id=target_model,
                        parent_id=asst_parent_id,
                    )

                # Sauvegarde des ponts d'outils pour la navigation future
                for c in proc.accumulated_calls:
                    orch.user_data_manager.save_tool_call(
                        c["id"], c["name"], c["args"], message_id=suture_msg_id, continuity_state=stream_cont
                    )

            # --- PERSISTANCE DES MÉTRIQUES CONTEXTUELLES ---
            if user_msg_id:
                cumulative_usage_stats["last_turn_msg_id"] = user_msg_id
            if cumulative_usage_stats.get("totalTokenCount", 0) > 0:
                orch.user_data_manager.save_context_stats(cumulative_usage_stats)
                yield {
                    "usage": {
                        "prompt_tokens": cumulative_usage_stats.get("promptTokenCount", 0),
                        "completion_tokens": cumulative_usage_stats.get("candidatesTokenCount", 0),
                        "total_tokens": cumulative_usage_stats.get("totalTokenCount", 0),
                        "prompt_tokens_details": {
                            "cached_tokens": int(cumulative_usage_stats.get("cachedContentTokenCount", 0) or 0),
                        },
                    }
                }
            turn_completed = True
            try:
                from echo_telemetry import record_telemetry_event
                in_tok = int(cumulative_usage_stats.get("promptTokenCount", 0) or 0)
                cached_tok = int(cumulative_usage_stats.get("cachedContentTokenCount", 0) or 0)
                out_tok = int(cumulative_usage_stats.get("candidatesTokenCount", 0) or 0)
                reas_tok = int(cumulative_usage_stats.get("thoughtsTokenCount", 0) or 0)
                turn_cost_usd = 0.0
                try:
                    from echo_pricing import compute_payg_cost_usd
                    turn_cost_usd = compute_payg_cost_usd(
                        current_engine_id or "",
                        applied_model or target_model or "",
                        input_tokens=in_tok,
                        cached_tokens=cached_tok,
                        output_tokens=out_tok,
                        reasoning_tokens=reas_tok,
                    )
                except Exception:
                    pass
                record_telemetry_event(
                    kind="llm_turn",
                    engine_id=current_engine_id or "",
                    model_id=applied_model or target_model or "",
                    thinking_level=(
                        ECHO_CHANNEL_THINKING_LEVEL
                        if chan_ctx
                        else ("boost" if turn_thinking_boost else str(user_valves.THINKING_POLICY or ""))
                    ),
                    chat_id=chat_id or "",
                    user_id=(__user__ or {}).get("id", ""),
                    trace_id=turn_trace_id,
                    span_id=turn_span_id,
                    input_tokens=in_tok,
                    cached_tokens=cached_tok,
                    output_tokens=out_tok,
                    reasoning_tokens=reas_tok,
                    cost_usd=turn_cost_usd,
                    duration_ms=max(0, int((time.perf_counter() - turn_t0) * 1000)),
                    status=turn_status,
                )
            except Exception:
                pass
            yield ""
        finally:
            final_turn_status = turn_status if (turn_completed and turn_status == "ok") else "error"
            if isinstance(caller_chan_ctx, dict):
                caller_chan_ctx["turn_status"] = final_turn_status
            if chan_ctx and chat_id and chat_id not in ("_new", "stateless_bypass"):
                try:
                    orch.user_data_manager.state_manager.save_session_setting("last_turn_status", final_turn_status)
                except Exception:
                    pass
            if turn_token is not None:
                ECHO_TURN_CONTEXT.reset(turn_token)
            if chan_token is not None:
                ECHO_CHANNEL_CONTEXT.reset(chan_token)
