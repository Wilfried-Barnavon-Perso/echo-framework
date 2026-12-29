# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo Core
author: Wilfried BARNAVON
version: 6.69.17.1
description: Fonctions cognitives et utilitaires pures.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.17.1: resolve_model_policy (_echo_model_policy/echo_model_policy, fallback SQLite, défaut AUTO:MODEL_ATHENA) et formulation binaire agnostique dans build_adapt_cognition_decl.
# 6.69.13.1: Clarification de build_adapt_cognition_decl (reset boost au nominal sur changement de moteur sans thinking='boost', combo target_model+boost en un appel et portée tour courant).
# 6.69.7.1: Retrait hook mock EchoGeminiClient dans call_distillation, routage direct EchoEngineRouter.call.
# 6.68.27.1: Résolution modèle effective compaction, broadcast_to_chat et émission privée echo_context_gauge post-compaction.
# 6.68.20.1: Découplage total de open_webui.models.{chats,chat_messages} via echo_host_store dans EchoCompactionEngine.
import ast
import os
import re
import sys
import json
import hashlib
import copy
import uuid
import time
import inspect
import functools
import contextlib
import contextvars
import threading
import logging
import unicodedata
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional, Set, Tuple
from pydantic.fields import FieldInfo
from echo_state_manager import EchoStateManager
from echo_aec import EchoAEC
import echo_i18n
import orjson
from echo_paths import (
    get_echo_db_path,
    get_echo_session_path,
    get_echo_version,
    sanitize_echo_id,
)
from echo_protocol import normalize_response_schema
from echo_channels import (
    ECHO_CHANNEL_CONTEXT,
    filter_tools_for_channel,
    get_channel_block_reason,
    resolve_active_channel_context,
)
from echo_prompts import CONTEXT_COMPACTION_ACK_MESSAGE, SYS_COMPACTION_DISTILL
from echo_constants import (
    CHARS_PER_TOKEN,
    AEC_REMINDERS,
    COMPACTION_COMPRESSED_SHARE_PCT,
    COMPACTION_MIN_TURNS_REQUIRED,
    COMPACTION_TARGET_CONTEXT_PCT,
    CONTEXT_REFUSAL_THRESHOLD,
    CONTEXT_TRUNCATE_THRESHOLD,
    CONTEXT_WARNING_THRESHOLD,
    ECHO_BASELINE_OVERHEAD_ESTIMATE,
    ECHO_AUTOMATION_CONTEXT,
    ECHO_SUBAGENT_CONTEXT,
    ECHO_BASE_DATA_DIR,
    ECHO_ACTIVATE_TOOL_PACKS_NAME,
    ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY,
    ECHO_COGNITIVE_TOOL_NAME,
    ECHO_TOOL_PACKS,
    ECHO_CODEX_INLINE_BLOB_MIN_CHARS,
    ECHO_CODEX_MAX_READ_BYTES,
    ECHO_CODEX_MAX_READ_LINES,
    ECHO_COMPACTION_CHECKPOINT_VERSION,
    ECHO_COMPACTION_MAX_CHECKPOINTS,
    ECHO_MAX_CONTEXT_SIZE,
    ECHO_MAX_PARALLEL_TOOLS_PER_TURN,
    ECHO_MODELS_REGISTRY,
    ECHO_MODEL_THINKING_ENUM,
    ECHO_MODEL_THINKING_SET,
    ECHO_PLUGIN_ROOT,
    ECHO_SYSTEM_PROMPT_FILENAME,
    ECHO_SYSTEM_COMMANDS_FILENAME,
    ECHO_SUBAGENT_PRUNE_KEEP_TAIL_MESSAGES,
    ECHO_THINKING_LIGHT_TASK,
    ECHO_TOOL_OUTPUT_PREVIEW_CHARS,
    MODEL_ENUM_REFERENCE,
    _extract_checkpoint_summary_entry,
    get_allowed_models,
    get_compaction_shares,
    get_descending_cascade,
    get_model_identity,
    get_tool_truncation_limit,
    is_automation_context,
    normalize_checkpoint_payload,
    parse_model_policy,
    parse_model_thinking_spec,
    prune_checkpoint_payload,
)

logger = logging.getLogger("ECHO_CORE")

def build_model_identity(m_id: str) -> str:
    if m_id == "aucun": return "aucun"
    cat = get_model_identity(m_id)
    return cat

def resolve_placeholders(text: str, model_id: str, model_origin: str = "unknown") -> str:
    if not isinstance(text, str): return text
    version = get_echo_version() or "##VERSION_ERR##"
    resolved = text.replace("##ECHO_VERSION##", version)
    resolved = resolved.replace("##MODEL_ID##", build_model_identity(model_id))
    resolved = resolved.replace("##MODEL_ORIGIN##", build_model_identity(model_origin))
    return resolved


_SYSTEM_XML_LOCK = threading.Lock()
_COMMANDS_CACHE: Dict[Tuple[str, int], Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], str]] = {}
_PROMPT_CACHE: Dict[Tuple[str, int, str, int], str] = {}


def _resolve_config_file(filename: str, config_dir: Optional[str] = None) -> Optional[Path]:
    """Résout le premier fichier XML existant dans les dossiers candidats."""
    if config_dir:
        candidates = [Path(config_dir)]
    else:
        plugin_root = Path(os.getenv("ECHO_PLUGIN_ROOT", ECHO_PLUGIN_ROOT))
        candidates = [
            plugin_root / "config",
            Path(ECHO_BASE_DATA_DIR),
            Path(__file__).resolve().parent.parent / "01-config",
        ]
    for folder in candidates:
        candidate = folder / filename
        if candidate.is_file():
            return candidate
    return None


def normalize_slash_command_key(raw: str) -> str:
    """Normalise une commande slash (sans '/', sans accents NFD, minuscule)."""
    cleaned = (raw or "").strip().lstrip("/")
    nfd = unicodedata.normalize("NFD", cleaned)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return stripped.lower()


def load_echo_commands_registry(
    config_dir: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], str]:
    """Charge et met en cache system-commands.xml (liste UI, table de lookup et addendum XML)."""
    cmds_path = _resolve_config_file(ECHO_SYSTEM_COMMANDS_FILENAME, config_dir=config_dir)
    if cmds_path is None:
        return [], {}, ""

    cmds_path_str = str(cmds_path)
    cmds_mtime_ns = cmds_path.stat().st_mtime_ns
    cache_key = (cmds_path_str, cmds_mtime_ns)

    with _SYSTEM_XML_LOCK:
        cached = _COMMANDS_CACHE.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached[0]), copy.deepcopy(cached[1]), cached[2]

    raw_xml = cmds_path.read_text(encoding="utf-8")
    root = ET.fromstring(raw_xml)
    desc = (root.findtext("description") or "").strip()

    ui_list: List[Dict[str, Any]] = []
    lookup_map: Dict[str, Dict[str, Any]] = {}
    addendum_lines: List[str] = ["<authorized_commands_registry>"]
    if desc:
        addendum_lines.append(f"  <description>{xml_escape(desc)}</description>")

    for cmd in root.findall("command"):
        cid = (cmd.attrib.get("id") or "").strip()
        slash = (cmd.attrib.get("slash") or "").strip()
        aliases_raw = (cmd.attrib.get("aliases") or "").strip()
        aliases_list = [a.strip() for a in aliases_raw.split(",") if a.strip()]
        accepts_args_bool = (cmd.attrib.get("accepts_args") or "false").strip().lower() in ("true", "1", "yes")
        ui_desc = (cmd.attrib.get("ui_description") or "").strip()
        directive_text = (cmd.text or "").strip()

        ui_list.append({
            "id": cid,
            "slash": slash,
            "aliases": aliases_list,
            "accepts_args": accepts_args_bool,
            "ui_description": ui_desc,
        })

        entry = {
            "id": cid,
            "slash": slash,
            "directive": directive_text,
            "accepts_args": accepts_args_bool,
            "ui_description": ui_desc,
        }
        for raw_key in [cid, slash, *aliases_list]:
            norm_key = normalize_slash_command_key(raw_key)
            if norm_key:
                lookup_map[norm_key] = entry

        attr_slash = xml_escape(slash, {'"': "&quot;"})
        addendum_lines.append(f'  <command id="{attr_slash}">{xml_escape(directive_text)}</command>')

    addendum_lines.append("</authorized_commands_registry>")
    addendum_xml = "\n".join(addendum_lines)

    with _SYSTEM_XML_LOCK:
        _COMMANDS_CACHE[cache_key] = (ui_list, lookup_map, addendum_xml)
        return copy.deepcopy(ui_list), copy.deepcopy(lookup_map), addendum_xml


def load_assembled_system_prompt(
    fallback_raw: Optional[str] = None,
    config_dir: Optional[str] = None,
) -> str:
    """Charge system-prompt.xml (ou fallback_raw), retire le prologue XML et injecte authorized_commands_registry."""
    prompt_path = _resolve_config_file(ECHO_SYSTEM_PROMPT_FILENAME, config_dir=config_dir)
    cmds_path = _resolve_config_file(ECHO_SYSTEM_COMMANDS_FILENAME, config_dir=config_dir)

    prompt_path_str = str(prompt_path) if prompt_path is not None else ""
    prompt_mtime_ns = prompt_path.stat().st_mtime_ns if prompt_path is not None else 0
    cmds_path_str = str(cmds_path) if cmds_path is not None else ""
    cmds_mtime_ns = cmds_path.stat().st_mtime_ns if cmds_path is not None else 0

    if prompt_path is not None:
        cache_key = (prompt_path_str, prompt_mtime_ns, cmds_path_str, cmds_mtime_ns)
        with _SYSTEM_XML_LOCK:
            cached_prompt = _PROMPT_CACHE.get(cache_key)
            if cached_prompt is not None:
                return cached_prompt
        raw = prompt_path.read_text(encoding="utf-8")
    else:
        raw = fallback_raw or ""

    body = re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", raw, count=1)
    _, _, addendum_xml = load_echo_commands_registry(config_dir=config_dir)

    if addendum_xml and "<authorized_commands_registry>" not in body:
        if "</system_prompt>" in body:
            body = body.replace("</system_prompt>", f"\n{addendum_xml}\n</system_prompt>", 1)
        else:
            body = f"{body.rstrip()}\n\n{addendum_xml}\n"

    if prompt_path is not None:
        cache_key = (prompt_path_str, prompt_mtime_ns, cmds_path_str, cmds_mtime_ns)
        with _SYSTEM_XML_LOCK:
            _PROMPT_CACHE[cache_key] = body

    return body


def extract_leading_slash_commands(
    text: str,
    config_dir: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Extrait les commandes /commande valides en tête de message utilisateur."""
    tokens = (text or "").lstrip().split()
    if not tokens:
        return []

    _, lookup_map, _ = load_echo_commands_registry(config_dir=config_dir)
    if not lookup_map:
        return []

    matched: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for tok in tokens:
        if not tok.startswith("/"):
            break
        if tok == "/" or "/" in tok[1:]:
            break
        key = normalize_slash_command_key(tok)
        entry = lookup_map.get(key)
        if entry is None:
            break
        cid = entry["id"]
        if cid not in seen_ids:
            seen_ids.add(cid)
            matched.append(entry)

    return matched


ECHO_SERIALIZED_COMMAND_RE = re.compile(r"</CMD:([a-zA-Z0-9_-]+)(?:\|([^>]*))?>")
_ECHO_SERIALIZED_COMPACT_RE = re.compile(
    r"[ \t]*</CMD:(?i:compact|compacter)(?:\|[^>]*)?>[ \t]*"
)


def extract_serialized_slash_commands(
    text: str,
    config_dir: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Extrait les commandes ECHO sérialisées </CMD:id|label> partout dans le texte.

    Retourne (matched_entries, has_compact) dans l'ordre d'apparition (dédupliqué).
    """
    raw = text or ""
    if "</CMD:" not in raw:
        return [], False

    _, lookup_map, _ = load_echo_commands_registry(config_dir=config_dir)
    matched: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    has_compact = False

    for m in ECHO_SERIALIZED_COMMAND_RE.finditer(raw):
        norm_key = normalize_slash_command_key(m.group(1))
        if norm_key in ("compact", "compacter"):
            has_compact = True
            continue
        entry = lookup_map.get(norm_key) if lookup_map else None
        if entry is None:
            continue
        cid = entry["id"]
        if cid not in seen_ids:
            seen_ids.add(cid)
            matched.append(entry)

    return matched, has_compact


def clean_serialized_slash_commands(
    text: str,
    config_dir: Optional[str] = None,
) -> str:
    """Nettoie les tags </CMD:...> pour <REQUETE_UTILISATEUR> : retire compact, rend /slash lisible."""
    raw = text or ""
    if "</CMD:" not in raw:
        return raw

    _, lookup_map, _ = load_echo_commands_registry(config_dir=config_dir)

    def _strip_compact(match: re.Match) -> str:
        span = match.group(0)
        if span.startswith((" ", "\t")) and span.endswith((" ", "\t")):
            return " "
        return ""

    cleaned = _ECHO_SERIALIZED_COMPACT_RE.sub(_strip_compact, raw)

    def _render_cmd(match: re.Match) -> str:
        raw_id = match.group(1) or ""
        raw_label = (match.group(2) or "").strip().lstrip("/")
        norm_key = normalize_slash_command_key(raw_id)
        entry = lookup_map.get(norm_key) if lookup_map else None
        if entry is not None:
            return entry["slash"]
        return f"/{raw_label or raw_id}"

    return ECHO_SERIALIZED_COMMAND_RE.sub(_render_cmd, cleaned)


def has_serialized_compact_command(messages: Any) -> bool:
    """Indique si le dernier message utilisateur contient une commande sérialisée </CMD:compact...>."""
    if not isinstance(messages, list):
        return False
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        texts: List[str] = []
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    txt = part.get("text")
                    if isinstance(txt, str):
                        texts.append(txt)
        _, has_compact = extract_serialized_slash_commands("\n".join(texts))
        return has_compact
    return False


def ensure_gemini_parts(content: Any, model_id: str = "unknown", model_origin: str = "unknown") -> List[Dict]:
    from engines import get_all_continuity_part_keys

    cont_keys = get_all_continuity_part_keys()
    parts = []
    if isinstance(content, str):
        if content.strip(): parts.append({"text": resolve_placeholders(content, model_id, model_origin)})
    elif isinstance(content, list):
        for p in content:
            if not isinstance(p, dict): continue
            new_part = {}
            if "text" in p: 
                new_part["text"] = resolve_placeholders(p["text"], model_id, model_origin)
            elif p.get("type") == "image_url" and "image_url" in p:
                url = p["image_url"].get("url", "")
                if url.startswith("data:"):
                    try:
                        mime, b64 = url.split(";", 1)[0].replace("data:", ""), url.split(",", 1)[1]
                        new_part["inlineData"] = {"mimeType": mime, "data": b64}
                    except Exception:
                        pass
            elif "inlineData" in p: 
                new_part["inlineData"] = p["inlineData"]
            elif "inline_data" in p: 
                new_part["inlineData"] = {"mimeType": p["inline_data"]["mime_type"], "data": p["inline_data"]["data"]}
            elif "functionCall" in p: 
                new_part["functionCall"] = p["functionCall"]
            elif "functionResponse" in p: 
                new_part["functionResponse"] = p["functionResponse"]
            
            if ("inlineData" in p or "inline_data" in p) and new_part:
                for meta_key in ("videoMetadata", "mediaResolution"):
                    if meta_key in p:
                        new_part[meta_key] = p[meta_key]

            for cont_key in cont_keys:
                if cont_key in p and new_part:
                    new_part[cont_key] = p[cont_key]
            
            if new_part: 
                parts.append(new_part)
    return parts

def estimate_token_size(content: Any) -> int:
    """Estime le poids cognitif (tokens) via une heuristique rapide sur la longueur de la chaîne."""
    from engines import get_all_continuity_part_keys

    cont_keys = get_all_continuity_part_keys()
    
    def _estimate_media_tokens(mime_type: str, b64_length: int) -> int:
        # Poids décodé estimé en Mo
        size_mb = (b64_length * 0.75) / (1024 * 1024)
        
        if mime_type.startswith("image/"):
            # 258 tokens de base + tuiles pour les hautes résolutions (approx. 1 tuile par 0.5 Mo)
            return 258 + int(size_mb / 0.5) * 258
        elif mime_type == "application/pdf":
            # Gemini facture 258 tokens par page. Moyenne d'environ 1 page / 100Ko
            return int(size_mb * 2500) or 258
        elif mime_type.startswith("audio/"):
            # ~32 tokens / sec. Un MP3 128kbps = ~1Mo / min -> ~1920 tokens / Mo
            return int(size_mb * 2000)
        elif mime_type.startswith("video/"):
            # ~263 tokens / sec. Vidéo compressée ~10Mo / min -> ~1578 tokens / Mo
            return int(size_mb * 1500)
        else:
            return 258 # Fallback générique

    def _calc_size(item: Any) -> int:
        if isinstance(item, dict):
            media_node = item.get("inlineData") or item.get("inline_data")
            if media_node and isinstance(media_node, dict):
                mime_type = media_node.get("mimeType", media_node.get("mime_type", "image/unknown"))
                b64_data = media_node.get("data", "")
                b64_length = len(b64_data) if isinstance(b64_data, str) else 0

                tokens = _estimate_media_tokens(mime_type, b64_length)

                for k, v in item.items():
                    if k in ("inlineData", "inline_data") or k in cont_keys:
                        continue
                    tokens += int(len(str(k)) / CHARS_PER_TOKEN)
                    tokens += _calc_size(v)
                return tokens
            elif "image_url" in item:
                tokens = 258
                for k, v in item.items():
                    if k != "image_url" and k not in cont_keys:
                        tokens += int(len(str(k)) / CHARS_PER_TOKEN)
                        tokens += _calc_size(v)
                return tokens
            else:
                tokens = 0
                for k, v in item.items():
                    if k in cont_keys:
                        continue
                    tokens += int(len(str(k)) / CHARS_PER_TOKEN)
                    tokens += _calc_size(v)
                return tokens
        elif isinstance(item, list):
            return sum(_calc_size(i) for i in item)
        elif isinstance(item, str):
            return int(len(item) / CHARS_PER_TOKEN)
        else:
            return int(len(str(item)) / CHARS_PER_TOKEN)

    if isinstance(content, (dict, list)):
        try:
            return _calc_size(content)
        except Exception:
            try:
                return int(len(orjson.dumps(content)) / CHARS_PER_TOKEN)
            except Exception:
                pass

    return int(len(str(content)) / CHARS_PER_TOKEN)

def prune_inline_media_history(
    history_list: list,
    keep_tail: int = ECHO_SUBAGENT_PRUNE_KEEP_TAIL_MESSAGES,
    skip_tail_prune: bool = False,
) -> int:
    """Élague les inlineData hors fenêtre récente tout en garantissant des parts non vides."""
    if skip_tail_prune or not isinstance(history_list, list):
        return 0
    eff_tail = max(0, int(keep_tail))
    cutoff = len(history_list) - eff_tail
    if cutoff <= 0:
        return 0
    pruned_count = 0
    for idx in range(cutoff):
        msg = history_list[idx]
        if not isinstance(msg, dict):
            continue
        parts = msg.get("parts")
        if not isinstance(parts, list):
            continue
        if not any(isinstance(p, dict) and "inlineData" in p for p in parts):
            continue
        kept = [p for p in parts if not (isinstance(p, dict) and "inlineData" in p)]
        if not kept:
            kept = [{"text": "[Capture multimodale ancienne élaguée]"}]
        msg["parts"] = kept
        pruned_count += 1
    return pruned_count


def smart_truncate_history(history: list, start_index: int = 0) -> int:
    """
    Supprime le bloc le plus ancien de l'historique de manière intelligente.
    Garantit l'intégrité structurelle des appels d'outils (functionCall + functionResponse)
    et l'alternance valide user/model sans laisser de message model en tête ni deux user consécutifs.
    Retourne la taille en tokens des éléments supprimés (0 si rien n'a été supprimé).
    """
    if len(history) <= start_index:
        return 0

    msg = history[start_index]
    role = msg.get("role") if isinstance(msg, dict) else None
    parts = msg.get("parts", []) if isinstance(msg, dict) else []
    removed_size = estimate_token_size(msg)
    is_call = isinstance(parts, list) and any(
        isinstance(p, dict) and "functionCall" in p for p in parts
    )

    history.pop(start_index)

    if is_call and start_index < len(history) and isinstance(history[start_index], dict):
        next_parts = history[start_index].get("parts", [])
        if isinstance(next_parts, list) and any(
            isinstance(p, dict) and "functionResponse" in p for p in next_parts
        ):
            removed_size += estimate_token_size(history[start_index])
            history.pop(start_index)
    elif not is_call and role == "user":
        while (
            start_index < len(history)
            and isinstance(history[start_index], dict)
            and history[start_index].get("role") == "model"
        ):
            m_msg = history.pop(start_index)
            removed_size += estimate_token_size(m_msg)
            m_parts = m_msg.get("parts", [])
            m_is_call = isinstance(m_parts, list) and any(
                isinstance(p, dict) and "functionCall" in p for p in m_parts
            )
            if m_is_call and start_index < len(history) and isinstance(history[start_index], dict):
                fr_parts = history[start_index].get("parts", [])
                if isinstance(fr_parts, list) and any(
                    isinstance(p, dict) and "functionResponse" in p for p in fr_parts
                ):
                    removed_size += estimate_token_size(history[start_index])
                    history.pop(start_index)

    if (
        start_index > 0
        and start_index < len(history)
        and isinstance(history[start_index - 1], dict)
        and isinstance(history[start_index], dict)
        and history[start_index - 1].get("role") == "user"
        and history[start_index].get("role") == "user"
    ):
        if start_index < len(history) - 1:
            removed_size += estimate_token_size(history[start_index])
            history.pop(start_index)
        else:
            prev_parts = history[start_index - 1].get("parts")
            cur_parts = history[start_index].get("parts")
            if isinstance(prev_parts, list) and isinstance(cur_parts, list):
                prev_parts.extend(cur_parts)
            else:
                removed_size += estimate_token_size(history[start_index])
            history.pop(start_index)

    return removed_size

def split_thought_process(text: str) -> Tuple[str, Optional[str]]:
    if not isinstance(text, str):
        return text, None
    thoughts_list: List[str] = []
    clean_text = text
    for pattern in (
        r'<details\b[^>]*\btype=["\']reasoning["\'][^>]*>(.*?)</details>',
        r"<(?:think|thought|thinking)>(.*?)</(?:think|thought|thinking)>",
    ):
        for match in re.finditer(pattern, clean_text, flags=re.DOTALL | re.IGNORECASE):
            if match.group(1).strip():
                thoughts_list.append(match.group(1).strip())
        clean_text = re.sub(pattern, "", clean_text, flags=re.DOTALL | re.IGNORECASE)
    if thoughts_list:
        return clean_text.strip(), "\n\n".join(thoughts_list)
    return text, None

_ECHO_IN_TOOL_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar("_ECHO_IN_TOOL_CALL", default=False)
_AEC_DRAIN_LOCKS: Dict[str, threading.Lock] = {}
_AEC_DRAIN_META_LOCK = threading.Lock()


def _get_aec_drain_lock(chat_id: str) -> threading.Lock:
    """Retourne un verrou thread-safe dédié au drainage AEC d'une session chat_id."""
    with _AEC_DRAIN_META_LOCK:
        lock = _AEC_DRAIN_LOCKS.get(chat_id)
        if lock is None:
            lock = threading.Lock()
            _AEC_DRAIN_LOCKS[chat_id] = lock
        return lock


def _drain_tool_aec_events(user_id: str = None, chat_id: str = None, metadata: dict = None) -> Optional[str]:
    """
    Draine et formate les événements système AEC en attente pour un outil.
    """
    aec_events = None
    if user_id and chat_id and metadata is not None:
        with _get_aec_drain_lock(chat_id):
            # [NOUVEAU] Rappels Cognitifs par Outil (AVANT le delta)
            call_count = metadata.get("_echo_tool_call_count", 0) + 1
            metadata["_echo_tool_call_count"] = call_count

            state_manager = None
            for reminder in AEC_REMINDERS:
                threshold = reminder.get("tool_calls_threshold", 0)
                if threshold > 0 and call_count % threshold == 0:
                    if state_manager is None:
                        state_manager = EchoStateManager(user_id=user_id, chat_id=chat_id)
                    EchoAEC.record_event(
                        state_manager=state_manager,
                        event_name=reminder["id"],
                        status="avertissement",
                        summary=reminder["message"],
                        resource_type="aec_directive"
                    )

            last_check = metadata.get("_echo_last_event_check_at")
            is_subagent = ECHO_SUBAGENT_CONTEXT.get().get("is_subagent", False)
            if last_check and not is_subagent:
                try:
                    state_manager = EchoStateManager(user_id=user_id, chat_id=chat_id)
                    delta = EchoAEC.get_pending_events(state_manager, float(last_check))
                    if delta:
                        # Résolution du fuseau horaire de l'utilisateur depuis les variables OWUI
                        user_tz_str = metadata.get("variables", {}).get("{{CURRENT_TIMEZONE}}", "UTC")
                        try:
                            user_tz = ZoneInfo(user_tz_str)
                        except Exception:
                            user_tz = ZoneInfo("UTC")

                        events = [{
                            "type": r.get("status", "unknown"),
                            "name": r.get("name", "unnamed"),
                            "mime": r.get("mime"),
                            "date": datetime.fromtimestamp(r.get("created_at", time.time()), tz=user_tz).strftime("%Y-%m-%d %H:%M:%S"),
                            "source": "Système" if r.get("resource_type") in ("aec_event", "aec_directive") else "outil/HUD",
                            "message": r.get("summary"),
                            "resource_type": r.get("resource_type")
                        } for r in delta]

                        # Nettoyage des clés avec des valeurs None
                        events = [{k: v for k, v in e.items() if v is not None} for e in events]

                        # Appel de la fonction factorisée
                        events_text = EchoAEC.render_system_events(sys_events=events)
                        if events_text:
                            aec_events = events_text
                            metadata["_echo_last_event_check_at"] = time.time()

                        # FIFO destructif : Purge EXCLUSIVE des événements purement système (AEC).
                        # Les fichiers (codex, uploads) remontés dans ce delta sont conservés.
                        for r in delta:
                            if r.get("resource_type") in ("aec_event", "aec_directive"):
                                try:
                                    state_manager.delete_resource(r.get("id"))
                                except Exception as e:
                                    print(f"[_drain_tool_aec_events] Erreur purge AEC {r.get('id')}: {e}")
                except Exception as e:
                    print(f"[_drain_tool_aec_events] Erreur Delta SQLite: {e}")

    return aec_events


def truncate_and_spill_tool_output(
    text: str,
    uid: Optional[str] = None,
    cid: Optional[str] = None,
    tool_name: str = "tool",
    call_id: Optional[str] = None,
    max_chars: Optional[int] = None,
) -> Tuple[str, Optional[dict]]:
    """
    Sauvegarde l'intégralité d'une sortie d'outil dépassant `max_chars` dans `tools_output/{output_id}.txt`
    et retourne un aperçu Head (50%) + Tail (50%) aligné sur les lignes ainsi que les métadonnées JSON de troncature.
    """
    if max_chars is None:
        max_chars = ECHO_TOOL_OUTPUT_PREVIEW_CHARS
    if not isinstance(text, str) or len(text) <= max_chars:
        return text, None
    stripped = text.lstrip()
    if stripped.startswith("--- CONTENU BASE64 ---") or stripped.startswith("⚠️ [SORTIE D'OUTIL TRONQUÉE :"):
        return text, None

    sub_ctx = ECHO_SUBAGENT_CONTEXT.get() or {}
    sub_sid = sub_ctx.get("sub_sid") if sub_ctx.get("is_subagent") else None
    safe_tool = sanitize_echo_id(tool_name or "tool", fallback="tool")
    if call_id:
        raw_cid = str(call_id).strip()
        prefix = "" if raw_cid.startswith("to_") else "to_"
        output_id = f"{prefix}{sanitize_echo_id(raw_cid, fallback=uuid.uuid4().hex[:8])}"
    elif sub_sid:
        output_id = f"to_{sanitize_echo_id(sub_sid)}_{safe_tool}_{uuid.uuid4().hex[:8]}"
    else:
        output_id = f"to_{safe_tool}_{uuid.uuid4().hex[:8]}"

    saved_on_disk = False
    if uid and cid:
        try:
            out_dir = get_echo_session_path(uid, cid, "tools_output")
            os.makedirs(out_dir, exist_ok=True)
            out_path = os.path.join(out_dir, f"{output_id}.txt")
            with open(out_path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            saved_on_disk = True
        except Exception as e:
            logger.warning(f"[truncate_and_spill_tool_output] Échec sauvegarde tools_output/{output_id}.txt: {e}")

    total_chars = len(text)
    total_lines = text.count("\n") + 1
    half = max_chars // 2

    # Alignement Head sur une fin de ligne
    head_cut = text.rfind("\n", 0, half)
    if head_cut <= half // 2:
        head_cut = half
    head_text = text[:head_cut]

    # Alignement Tail sur un début de ligne
    tail_start_idx = total_chars - half
    tail_nl = text.find("\n", tail_start_idx)
    if tail_nl != -1 and tail_nl < total_chars - (half // 2):
        tail_start_idx = tail_nl + 1
    tail_text = text[tail_start_idx:]

    head_end_line = head_text.count("\n") + 1
    tail_start_line = text.count("\n", 0, tail_start_idx) + 1
    omitted_start_line = head_end_line + 1 if text[head_cut:head_cut + 1] == "\n" else head_end_line
    omitted_end_line = (tail_start_line - 1) if (tail_start_idx > 0 and text[tail_start_idx - 1] == "\n") else tail_start_line
    omitted_end_line = max(omitted_start_line, omitted_end_line)
    omitted_chars = max(0, tail_start_idx - head_cut)
    omitted_lines = max(0, omitted_end_line - omitted_start_line + 1)
    suggested_end = min(omitted_end_line, omitted_start_line + ECHO_CODEX_MAX_READ_LINES - 1)

    if saved_on_disk:
        header = (
            f"⚠️ [SORTIE D'OUTIL TRONQUÉE : {total_chars} caractères ({total_lines} lignes) > plafond inline de {max_chars} caractères]\n"
            f"L'intégralité de la sortie est sauvegardée dans `tools_output/{output_id}.txt` (output_id: `{output_id}`).\n"
            f"- Extraction ciblée : Le Modèle DOIT utiliser `read_tool_output(output_id=\"{output_id}\", search_pattern=\"...\")` ou cibler la plage utile.\n"
            f"- Restitution exhaustive ou verbatim exigée : Il est ABSOLUMENT INTERDIT de synthétiser ou d'extrapoler depuis cet aperçu partiel ; "
            f"Le Modèle DOIT lire l'intégralité des lignes {omitted_start_line} à {omitted_end_line} par fenêtres de {ECHO_CODEX_MAX_READ_LINES} lignes "
            f"(parallélisables jusqu'à {ECHO_MAX_PARALLEL_TOOLS_PER_TURN} appels `read_tool_output` par tour ; "
            f"1ère fenêtre : `read_tool_output(output_id=\"{output_id}\", start_line={omitted_start_line}, end_line={suggested_end})`).\n"
            f"- Nettoyage : Le Modèle DOIT appeler `delete_tool_output(output_id=\"{output_id}\")` dès l'exploitation terminée.\n\n"
        )
        mid_marker = (
            f"\n\n... [TRONQUÉ : {omitted_chars} caractères ({omitted_lines} lignes) omis — "
            f"Lignes {omitted_start_line} à {omitted_end_line} disponibles par fenêtres via "
            f"read_tool_output(output_id=\"{output_id}\", start_line={omitted_start_line}, end_line={suggested_end})] ...\n\n"
        )
    else:
        header = f"⚠️ [SORTIE D'OUTIL TRONQUÉE : {total_chars} caractères ({total_lines} lignes) > plafond inline de {max_chars} caractères]\n\n"
        mid_marker = f"\n\n... [TRONQUÉ : {omitted_chars} caractères ({omitted_lines} lignes) omis au milieu] ...\n\n"

    preview_text = (
        f"{header}"
        f"--- DÉBUT DE LA SORTIE (Lignes 1 à {head_end_line}) ---\n"
        f"{head_text}"
        f"{mid_marker}"
        f"--- FIN DE LA SORTIE (Lignes {tail_start_line} à {total_lines}) ---\n"
        f"{tail_text}"
    )
    spill_meta = {
        "truncated": True,
        "output_id": output_id if saved_on_disk else None,
        "total_chars": total_chars,
        "total_lines": total_lines,
        "omitted_lines_range": [omitted_start_line, omitted_end_line],
        "next_tools": {"read": "read_tool_output", "delete": "delete_tool_output"} if saved_on_disk else None,
    }
    return preview_text, spill_meta


def paginate_lines_window(
    lines: List[str],
    start_line: Optional[int] = 1,
    end_line: Optional[int] = None,
    max_lines: Optional[int] = None,
    max_bytes: Optional[int] = None,
    with_line_numbers: bool = False,
) -> dict:
    """
    Extrait une fenêtre paginée bornée en lignes (`ECHO_CODEX_MAX_READ_LINES`) et en octets UTF-8
    (`ECHO_CODEX_MAX_READ_BYTES`) à partir d'une liste de lignes.
    Mutualisé entre `read_codex` et `read_tool_output`.
    """
    lim_lines = int(max_lines) if max_lines is not None else ECHO_CODEX_MAX_READ_LINES
    lim_bytes = int(max_bytes) if max_bytes is not None else ECHO_CODEX_MAX_READ_BYTES
    total_lines = len(lines)
    s = max(1, int(start_line)) if start_line is not None else 1

    if total_lines == 0:
        return {
            "selected_lines": [],
            "start_line": 0,
            "end_line": 0,
            "total_lines": 0,
            "lines_returned": 0,
            "has_more": False,
            "next_start_line": None,
            "next_end_line": None,
            "out_of_range": False,
            "truncated_lines": [],
        }

    if s > total_lines:
        return {
            "selected_lines": [],
            "start_line": s,
            "end_line": 0,
            "total_lines": total_lines,
            "lines_returned": 0,
            "has_more": False,
            "next_start_line": None,
            "next_end_line": None,
            "out_of_range": True,
            "truncated_lines": [],
        }

    req_e = int(end_line) if end_line is not None else (s + lim_lines - 1)
    max_e = min(total_lines, req_e, s + lim_lines - 1)

    selected: List[str] = []
    truncated_lines: List[int] = []
    acc_bytes = 0
    actual_e = s - 1
    for ln_no in range(s, max_e + 1):
        entry = f"L{ln_no}: {lines[ln_no - 1]}" if with_line_numbers else lines[ln_no - 1]
        raw_utf8 = entry.encode("utf-8")
        entry_bytes = len(raw_utf8) + 1
        if acc_bytes + entry_bytes > lim_bytes:
            if not selected:
                head_b = max(256, lim_bytes // 2)
                tail_b = max(128, lim_bytes // 4)
                head_str = raw_utf8[:head_b].decode("utf-8", errors="ignore")
                tail_str = raw_utf8[-tail_b:].decode("utf-8", errors="ignore")
                omitted_chars = max(0, len(entry) - len(head_str) - len(tail_str))
                marker = (
                    f" ... [LIGNE {ln_no} TRONQUÉE : {len(raw_utf8)} octets > plafond {lim_bytes} octets "
                    f"({omitted_chars} caractères omis — utiliser manage_sandbox pour inspecter cette ligne intégralement)] ... "
                )
                truncated_entry = f"{head_str}{marker}{tail_str}"
                selected.append(truncated_entry)
                truncated_lines.append(ln_no)
                acc_bytes += len(truncated_entry.encode("utf-8")) + 1
                actual_e = ln_no
            break
        selected.append(entry)
        acc_bytes += entry_bytes
        actual_e = ln_no

    has_more = actual_e < total_lines
    next_s = actual_e + 1 if has_more else None
    next_e = min(total_lines, next_s + lim_lines - 1) if next_s else None

    return {
        "selected_lines": selected,
        "start_line": s,
        "end_line": actual_e,
        "total_lines": total_lines,
        "lines_returned": len(selected),
        "has_more": has_more,
        "next_start_line": next_s,
        "next_end_line": next_e,
        "out_of_range": False,
        "truncated_lines": truncated_lines,
    }


_INLINE_B64_RE_CACHE: Dict[int, re.Pattern] = {}
_B64_SLOT_TOKEN_RE = re.compile(r"__ECHO_B64_SLOT_\d+_[0-9a-f]{8}__")


def extract_llm_response_text(
    data: Optional[dict],
    *,
    strip_fences: bool = False,
) -> Tuple[str, bool, Optional[str]]:
    """Extrait le texte final (hors parts `thought`) et détecte une troncature `MAX_TOKENS`."""
    if not isinstance(data, dict):
        return "", False, None
    target = data.get("response", data) if isinstance(data.get("response"), dict) else data
    candidates = target.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        return "", False, None

    cand0 = candidates[0]
    raw_fr = cand0.get("finishReason")
    finish_reason = str(raw_fr).strip() if raw_fr is not None else None
    is_truncated = finish_reason == "MAX_TOKENS"

    content = cand0.get("content")
    parts = content.get("parts", []) if isinstance(content, dict) else []
    if not isinstance(parts, list):
        parts = []
    text_parts = [
        p.get("text", "")
        for p in parts
        if isinstance(p, dict) and not p.get("thought") and isinstance(p.get("text"), str)
    ]
    raw = "".join(text_parts)
    if strip_fences:
        raw = raw.strip()
        if raw.startswith("```"):
            fence_lines = raw.split("\n")
            if len(fence_lines) >= 3 and fence_lines[-1].strip() == "```":
                raw = "\n".join(fence_lines[1:-1])
    return raw, is_truncated, finish_reason


def dehydrate_inline_base64_blobs(
    text: str,
    min_chars: Optional[int] = None,
) -> Tuple[str, Dict[str, str]]:
    """Remplace les payloads `data:...;base64,` volumineux par des marqueurs déterministes réversibles."""
    if not text:
        return text or "", {}
    if min_chars is None:
        threshold = max(1, int(ECHO_CODEX_INLINE_BLOB_MIN_CHARS))
    else:
        threshold = max(1, int(min_chars))

    pattern = _INLINE_B64_RE_CACHE.get(threshold)
    if pattern is None:
        pattern = re.compile(
            rf"(data:[a-zA-Z0-9.+/-]+;base64,)([A-Za-z0-9+/=\s]{{{threshold},}})"
        )
        _INLINE_B64_RE_CACHE[threshold] = pattern

    slot_map: Dict[str, str] = {}

    def _replace(match: re.Match) -> str:
        prefix = match.group(1)
        payload = match.group(2)
        core_b64 = payload.rstrip()
        trailing_ws = payload[len(core_b64):]
        if len(core_b64) < threshold:
            return match.group(0)
        sha8 = hashlib.sha256(core_b64.encode("utf-8")).hexdigest()[:8]
        token = f"__ECHO_B64_SLOT_{len(slot_map)}_{sha8}__"
        slot_map[token] = core_b64
        return f"{prefix}{token}{trailing_ws}"

    dehydrated = pattern.sub(_replace, text)
    return dehydrated, slot_map


def rehydrate_inline_base64_blobs(
    text: str,
    slot_map: Dict[str, str],
) -> Tuple[str, List[str]]:
    """Réinjecte les payloads Base64 masqués et signale tout marqueur résiduel ou altéré."""
    restored = text or ""
    for token, raw_b64 in (slot_map or {}).items():
        if token in restored:
            restored = restored.replace(token, raw_b64)

    dangling = _B64_SLOT_TOKEN_RE.findall(restored)
    if "__ECHO_B64_SLOT_" in restored and not dangling:
        dangling = ["__ECHO_B64_SLOT_"]
    return restored, dangling


# Hygiène déterministe anti-injection indirecte (SSOT)
# Préserve U+200C (ZWNJ) et U+200D (ZWJ) pour les emojis composés et langues RTL/indic.
_INVISIBLE_ATTACK_CHARS_RE = re.compile(
    r"[\u200b\u202a-\u202e\u2060\u2066-\u2069\U000e0000-\U000e007f]"
)
_PROTOCOL_TAG_RE = re.compile(
    r"<(?=(?:/?(?:REQUETE_UTILISATEUR|REQUETE_ORCHESTRATEUR|system_prompt"
    r"|CONTRAT_RELAIS|MESSAGE_PAIR|ECHO_MESSAGE)(?=[\s/>])"
    r"|/artifact(?=[\s>])"
    r"|artifact\s+id=[\"']?AEC_))",
    re.IGNORECASE,
)
# Outils de lecture brute du code/spillover ECHO : préservent littéralement les balises XML source.
# manage_terminal est volontairement NON exempté (sorties shell/curl/logs potentiellement non fiables).
ECHO_RAW_CODE_READER_TOOLS = frozenset({"read_codex", "read_tool_output"})


def sanitize_tool_output_text(text: str, escape_protocol_tags: bool = False) -> str:
    """Purge les caractères Unicode invisibles/bidi et neutralise optionnellement les balises protocolaires ECHO."""
    if not isinstance(text, str) or not text:
        return text
    cleaned = _INVISIBLE_ATTACK_CHARS_RE.sub("", text)
    if escape_protocol_tags:
        cleaned = _PROTOCOL_TAG_RE.sub("&lt;", cleaned)
    return cleaned


def _sanitize_final_tool_payload(payload: dict, tool_name: str) -> dict:
    """Applique l'hygiène finale avant spillover (couvre orchestrateur et sous-agents)."""
    escape_tags = tool_name not in ECHO_RAW_CODE_READER_TOOLS
    if isinstance(payload.get("text"), str):
        payload["text"] = sanitize_tool_output_text(payload["text"], escape_protocol_tags=escape_tags)
    if isinstance(payload.get("error"), str):
        payload["error"] = sanitize_tool_output_text(payload["error"], escape_protocol_tags=escape_tags)
    return payload


def wrap_tool_output(
    text: str,
    status: dict = None,
    echo_tool_multiparts: List[dict] = None,
    user_id: str = None,
    chat_id: str = None,
    metadata: dict = None,
    model_requested: str = None,
    model_used: str = None,
    reason: str = None,
    skip_truncation: bool = False,
) -> dict:
    """
    Enveloppe le résultat d'un outil ECHO avec métadonnées de statut, multiparts,
    drainage automatique des événements AEC, et traçabilité de cascade de modèles.
    """
    s = dict(status) if status else {"status": "success"}
    raw_st = s.get("status")
    if isinstance(raw_st, int) and not isinstance(raw_st, bool):
        s.setdefault("http_status", raw_st)
        if raw_st >= 400:
            s["status"] = "error"
            s.setdefault("error_code", f"http_{raw_st}")
        else:
            s["status"] = "success"
    elif isinstance(raw_st, str) and raw_st.strip().lower() in (
        "critical_error",
        "cascade_exhausted",
        "empty_response",
    ):
        s.setdefault("error_code", raw_st.strip().lower())
        s["status"] = "error"
    if model_requested or model_used:
        if model_requested:
            s["model_requested"] = model_requested
        if model_used:
            s["model_used"] = model_used
        if model_requested and model_used and model_requested != model_used:
            s["status"] = "warning"
            s["warning"] = reason or f"{model_requested} unavailable"
            text = f"[Modèle effectif : {model_used} (demandé : {model_requested})]\n\n{text}"

    aec_events = _drain_tool_aec_events(user_id=user_id, chat_id=chat_id, metadata=metadata)

    text = sanitize_tool_output_text(text, escape_protocol_tags=False)

    out = {
        "text": text,
        "aec_events": aec_events,
        "status": s,
        "echo_tool_multiparts": echo_tool_multiparts or []
    }
    if isinstance(s, dict) and str(s.get("status") or "").strip().lower() in ("error", "failed"):
        out["error"] = str(s.get("error") or text or "Tool error")
    if user_id and chat_id and metadata is not None:
        out["_aec_drained"] = True
    if skip_truncation:
        out["_skip_truncation"] = True
    return out


def _infer_string_status(text_str: str) -> str:
    """
    Infère un statut succès / warning / erreur depuis une chaîne brute de retour d'outil.
    """
    if not isinstance(text_str, str):
        return "success"
    t = text_str.lower().strip()
    if t.startswith(("opération annulée", "[annulé]", "annulé")):
        return "cancelled"
    if t.startswith((
        "❌", "[erreur]", "erreur", "error", "[error]", "exception",
        "échec", "[échec]", "refus", "action refusée", "action interdite", "accès refusé", "blocage",
    )):
        return "error"
    if t.startswith(("⚠️", "[attention]", "attention", "warning", "[warning]")):
        return "warning"
    return "success"


def apply_tool_spillover(
    payload: dict,
    uid: Optional[str] = None,
    cid: Optional[str] = None,
    tool_name: str = "tool",
    call_id: Optional[str] = None,
    is_subagent: bool = False,
    is_error: bool = False,
    text_key: str = "text",
) -> dict:
    """
    Applique de façon unifiée la politique SSOT de délestage tools_output/ (3 régimes)
    sur un dictionnaire de retour d'outil (Orchestrateur ou Sous-Agent).
    Consomme systématiquement la clé interne '_skip_truncation'.
    """
    skip_trunc = bool(payload.pop("_skip_truncation", False))
    if is_error:
        return payload
    st = payload.get("status")
    if isinstance(st, dict) and st.get("status") == "error":
        return payload
    raw_text = payload.get(text_key)
    if not isinstance(raw_text, str):
        return payload

    max_chars = get_tool_truncation_limit(
        tool_name, skip_truncation=skip_trunc, is_subagent=is_subagent
    )
    if max_chars is None:
        return payload

    preview_text, spill_meta = truncate_and_spill_tool_output(
        raw_text,
        uid=uid,
        cid=cid,
        tool_name=tool_name,
        call_id=call_id,
        max_chars=max_chars,
    )
    if spill_meta:
        payload[text_key] = preview_text
        if text_key == "text":
            if not isinstance(payload.get("status"), dict):
                payload["status"] = {"status": str(payload.get("status") or "success")}
            payload["status"].update(spill_meta)
        else:
            payload.update(spill_meta)
    return payload


def _apply_final_spillover(out: dict, uid: Optional[str], cid: Optional[str], is_nested: bool, tool_name: str) -> dict:
    is_subagent_ctx = bool((ECHO_SUBAGENT_CONTEXT.get() or {}).get("is_subagent"))
    if is_nested or is_subagent_ctx:
        return out
    return apply_tool_spillover(out, uid=uid, cid=cid, tool_name=tool_name, is_subagent=False)


def _finalize_tool_result(
    res: Any,
    uid: Optional[str] = None,
    cid: Optional[str] = None,
    meta_dict: Optional[dict] = None,
    is_nested: bool = False,
    tool_name: str = "tool",
) -> Any:
    """
    Finalise le résultat d'un outil en gérant la sérialisation Pydantic,
    le drainage AEC unifié et la purge absolue de la clé interne '_aec_drained'.
    """
    if hasattr(res, "model_dump") and callable(getattr(res, "model_dump")):
        res = res.model_dump()
    elif hasattr(res, "dict") and callable(getattr(res, "dict")):
        res = res.dict()

    if isinstance(res, tuple):
        return tuple(
            _finalize_tool_result(item, uid=uid, cid=cid, meta_dict=meta_dict, is_nested=is_nested, tool_name=tool_name)
            if isinstance(item, (dict, str, list)) or hasattr(item, "model_dump") or hasattr(item, "dict")
            else item
            for item in res
        )

    if isinstance(res, dict):
        is_canonical = (
            isinstance(res.get("text"), str)
            and isinstance(res.get("status"), dict)
            and "echo_tool_multiparts" in res
        )
        if not is_canonical:
            already_drained = bool(res.pop("_aec_drained", False))
            skip_trunc = bool(res.pop("_skip_truncation", False))
            raw_st = res.get("status")
            st_val = (
                str(raw_st.get("status") or "").strip().lower()
                if isinstance(raw_st, dict)
                else str(raw_st or "").strip().lower()
            )
            is_err_dict = st_val in ("error", "failed") or (
                "error" in res and "text" not in res and st_val not in ("success", "warning", "ok")
            )
            extra_meta = {
                k: v for k, v in res.items()
                if k not in ("text", "aec_events", "echo_tool_multiparts", "status")
            }
            base_st = dict(raw_st) if isinstance(raw_st, dict) else {}
            if is_err_dict:
                err_msg = str(
                    res.get("text") or res.get("message") or res.get("error")
                    or base_st.get("error") or "Tool error"
                )
                merged_st = {**extra_meta, **base_st, "status": "error"}
                merged_st.setdefault("error", err_msg)
                merged_st.setdefault("error_code", "tool_error")
                txt_out = err_msg
            else:
                txt_out = (
                    res["text"]
                    if isinstance(res.get("text"), str)
                    else orjson.dumps(extra_meta, option=orjson.OPT_INDENT_2).decode("utf-8")
                )
                merged_st = {
                    **extra_meta,
                    **base_st,
                    "status": str(
                        base_st.get("status")
                        or (raw_st if isinstance(raw_st, str) and raw_st else "success")
                    ),
                }
            out = wrap_tool_output(
                text=txt_out,
                status=merged_st,
                echo_tool_multiparts=res.get("echo_tool_multiparts"),
                user_id=uid if (not is_nested and not already_drained) else None,
                chat_id=cid if (not is_nested and not already_drained) else None,
                metadata=meta_dict if (not is_nested and not already_drained) else None,
                skip_truncation=skip_trunc,
            )
            if res.get("aec_events") and not out.get("aec_events"):
                out["aec_events"] = res["aec_events"]
            out.pop("_aec_drained", False)
            return _apply_final_spillover(_sanitize_final_tool_payload(out, tool_name), uid, cid, is_nested, tool_name)
        already_drained = res.pop("_aec_drained", False)
        if not already_drained and not is_nested and uid and meta_dict is not None:
            aec_events = _drain_tool_aec_events(user_id=uid, chat_id=cid, metadata=meta_dict)
            if aec_events:
                if "text" in res:
                    if not res.get("aec_events"):
                        res["aec_events"] = aec_events
                else:
                    res["aec_events"] = aec_events
        res.pop("_aec_drained", False)
        if (
            isinstance(res.get("status"), dict)
            and str(res["status"].get("status") or "").strip().lower() in ("error", "failed")
            and not res.get("error")
        ):
            res["error"] = str(res["status"].get("error") or res.get("text") or "Tool error")
        return _apply_final_spillover(_sanitize_final_tool_payload(res, tool_name), uid, cid, is_nested, tool_name)

    if isinstance(res, str):
        status_val = _infer_string_status(res)
        out = wrap_tool_output(
            text=res,
            status={"status": status_val},
            user_id=uid if not is_nested else None,
            chat_id=cid if not is_nested else None,
            metadata=meta_dict if not is_nested else None
        )
        out.pop("_aec_drained", False)
        return _apply_final_spillover(_sanitize_final_tool_payload(out, tool_name), uid, cid, is_nested, tool_name)

    text_val = "" if res is None else (orjson.dumps(res).decode("utf-8") if isinstance(res, list) else str(res))
    out = wrap_tool_output(
        text=text_val,
        status={"status": "success"},
        user_id=uid if not is_nested else None,
        chat_id=cid if not is_nested else None,
        metadata=meta_dict if not is_nested else None
    )
    out.pop("_aec_drained", False)
    return _apply_final_spillover(_sanitize_final_tool_payload(out, tool_name), uid, cid, is_nested, tool_name)


def echo_tool(
    func=None,
    *,
    on_demand: Optional[bool] = None,
    pack_id: Optional[str] = None,
):
    """
    Décorateur universel pour les outils ECHO (asynchrones ou synchrones).

    Fonctionnalités :
    1. Introspection de signature et exposition transparente de __user__ et __metadata__
       pour permettre l'injection automatique par Open WebUI sans contraindre l'outil.
    2. Extraction du schéma de retour Pydantic (responseSchema) vers __echo_response_schema__.
    3. Drainage automatique et dédupliqué des événements AEC via le contexte d'appel (_ECHO_IN_TOOL_CALL).
    4. Normalisation automatique du retour (dict wrap_tool_output, Pydantic model_dump, str).
    """
    def _decorate(target_fn):
        mod = sys.modules.get(target_fn.__module__)
        resolved_pack = (
            pack_id
            if pack_id is not None
            else getattr(mod, "ECHO_TOOL_PACK", None)
        )
        mod_file = str(getattr(mod, "__file__", "") or "").replace("\\", "/")
        is_owui_tool = (
            str(getattr(target_fn, "__module__", "")).startswith(
                "echo_runtime_tool_"
            )
            or "/12-owui-tools/" in mod_file
            or "/owui-tools/" in mod_file
        )
        if resolved_pack is not None:
            if resolved_pack not in ECHO_TOOL_PACKS:
                raise ValueError(
                    f"[echo_tool] pack_id inconnu '{resolved_pack}' "
                    f"sur {target_fn.__name__}"
                )
        elif is_owui_tool:
            raise ValueError(
                f"[echo_tool] ECHO_TOOL_PACK manquant sur le module "
                f"de {target_fn.__name__}"
            )
        effective_on_demand = (
            False
            if (resolved_pack is None and on_demand is None)
            else (True if on_demand is None else bool(on_demand))
        )

        sig = inspect.signature(target_fn)
        params = list(sig.parameters.values())
        func_params = sig.parameters
        has_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params
        )
        pos_param_names = [
            p.name
            for p in params
            if p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        field_defaults = [
            (
                pos_param_names.index(p.name)
                if p.name in pos_param_names
                else None,
                p.name,
                p.default,
            )
            for p in params
            if isinstance(p.default, FieldInfo)
        ]

        # Introspection du type de retour pour responseSchema
        response_schema = None
        return_annotation = sig.return_annotation
        if (
            return_annotation is not inspect.Signature.empty
            and return_annotation is not None
        ):
            try:
                response_schema = normalize_response_schema(return_annotation)
            except Exception as e:
                logger.debug(
                    f"[echo_tool] Impossible de normaliser "
                    f"le schéma de retour: {e}"
                )

        # Construction de la signature exposée à Open WebUI
        # (avec __user__ et __metadata__)
        extra_params = []
        if "__user__" not in func_params:
            extra_params.append(
                inspect.Parameter(
                    "__user__",
                    inspect.Parameter.KEYWORD_ONLY,
                    default=None,
                    annotation=dict,
                )
            )
        if "__metadata__" not in func_params:
            extra_params.append(
                inspect.Parameter(
                    "__metadata__",
                    inspect.Parameter.KEYWORD_ONLY,
                    default=None,
                    annotation=dict,
                )
            )

        if extra_params:
            var_kw_idx = next(
                (
                    i
                    for i, p in enumerate(params)
                    if p.kind == inspect.Parameter.VAR_KEYWORD
                ),
                None,
            )
            if var_kw_idx is not None:
                exposed_params = (
                    params[:var_kw_idx] + extra_params + params[var_kw_idx:]
                )
            else:
                exposed_params = params + extra_params
            exposed_sig = sig.replace(parameters=exposed_params)
        else:
            exposed_sig = sig

        def _prepare_call_kwargs(
            args: tuple, kwargs: dict
        ) -> Tuple[dict, Optional[str], Optional[str], Optional[dict]]:
            user_arg = kwargs.get("__user__")
            meta_arg = kwargs.get("__metadata__")
            uid = user_arg.get("id") if isinstance(user_arg, dict) else None
            cid = (
                meta_arg.get("chat_id")
                if isinstance(meta_arg, dict)
                else None
            )
            meta_dict = meta_arg if isinstance(meta_arg, dict) else None

            if not has_var_kw:
                call_kwargs = {
                    k: v for k, v in kwargs.items() if k in func_params
                }
            else:
                call_kwargs = dict(kwargs)
                if "__user__" not in func_params:
                    call_kwargs.pop("__user__", None)
                if "__metadata__" not in func_params:
                    call_kwargs.pop("__metadata__", None)

            if field_defaults:
                for pos_idx, name, finfo in field_defaults:
                    if pos_idx is not None and pos_idx < len(args):
                        continue
                    if name not in call_kwargs or isinstance(
                        call_kwargs[name], FieldInfo
                    ):
                        if finfo.is_required():
                            hint = (
                                f" ({finfo.description})"
                                if finfo.description
                                else ""
                            )
                            raise TypeError(
                                f"{target_fn.__name__}() missing required "
                                f"argument: '{name}'{hint}"
                            )
                        call_kwargs[name] = finfo.get_default(
                            call_default_factory=True
                        )

            return call_kwargs, uid, cid, meta_dict

        @contextlib.contextmanager
        def _tool_call_scope(args: tuple, kwargs: dict):
            call_kwargs, uid, cid, meta_dict = _prepare_call_kwargs(
                args, kwargs
            )
            chan_ctx = resolve_active_channel_context(uid, cid, meta_dict)
            chan_token = (
                ECHO_CHANNEL_CONTEXT.set(chan_ctx) if chan_ctx else None
            )
            is_nested = _ECHO_IN_TOOL_CALL.get()
            token = _ECHO_IN_TOOL_CALL.set(True)
            auto_token = None
            if is_automation_context(meta_dict):
                auto_id = (
                    (meta_dict or {}).get("automation_id")
                    or (
                        ((meta_dict or {}).get("user_message") or {}).get(
                            "meta"
                        )
                        or {}
                    ).get("automation_id")
                )
                auto_token = ECHO_AUTOMATION_CONTEXT.set(
                    {"is_automation": True, "automation_id": auto_id}
                )
            try:
                block_reason = (
                    get_channel_block_reason(
                        target_fn.__name__, call_kwargs, chan_ctx
                    )
                    if chan_ctx
                    else None
                )
                blocked_res = (
                    wrap_tool_output(
                        text=f"❌ {block_reason}",
                        status={
                            "status": "error",
                            "error_code": "channel_forbidden",
                            "error": block_reason,
                        },
                        user_id=uid if not is_nested else None,
                        chat_id=cid if not is_nested else None,
                        metadata=meta_dict if not is_nested else None,
                    )
                    if block_reason
                    else None
                )
                yield (
                    call_kwargs,
                    uid,
                    cid,
                    meta_dict,
                    is_nested,
                    blocked_res,
                )
            finally:
                if auto_token is not None:
                    ECHO_AUTOMATION_CONTEXT.reset(auto_token)
                if chan_token is not None:
                    ECHO_CHANNEL_CONTEXT.reset(chan_token)
                _ECHO_IN_TOOL_CALL.reset(token)

        if inspect.iscoroutinefunction(target_fn):
            @functools.wraps(target_fn)
            async def wrapper(*args, **kwargs):
                with _tool_call_scope(args, kwargs) as (
                    call_kwargs,
                    uid,
                    cid,
                    meta_dict,
                    is_nested,
                    blocked_res,
                ):
                    t0 = time.perf_counter()
                    obs_status = "ok"
                    obs_error_code = ""
                    try:
                        res = (
                            blocked_res
                            if blocked_res is not None
                            else await target_fn(*args, **call_kwargs)
                        )
                        obs_status, obs_error_code = _extract_tool_obs_status(
                            res, blocked=(blocked_res is not None)
                        )
                    except BaseException as exc:
                        obs_status = "error"
                        obs_error_code = type(exc).__name__
                        raise
                    finally:
                        duration_ms = max(0, int((time.perf_counter() - t0) * 1000))
                        _record_tool_observability(
                            target_fn.__name__, uid, cid, duration_ms, obs_status, obs_error_code
                        )
                return _finalize_tool_result(
                    res,
                    uid=uid,
                    cid=cid,
                    meta_dict=meta_dict,
                    is_nested=is_nested,
                    tool_name=target_fn.__name__,
                )
        else:
            @functools.wraps(target_fn)
            def wrapper(*args, **kwargs):
                with _tool_call_scope(args, kwargs) as (
                    call_kwargs,
                    uid,
                    cid,
                    meta_dict,
                    is_nested,
                    blocked_res,
                ):
                    t0 = time.perf_counter()
                    obs_status = "ok"
                    obs_error_code = ""
                    try:
                        res = (
                            blocked_res
                            if blocked_res is not None
                            else target_fn(*args, **call_kwargs)
                        )
                        obs_status, obs_error_code = _extract_tool_obs_status(
                            res, blocked=(blocked_res is not None)
                        )
                    except BaseException as exc:
                        obs_status = "error"
                        obs_error_code = type(exc).__name__
                        raise
                    finally:
                        duration_ms = max(0, int((time.perf_counter() - t0) * 1000))
                        _record_tool_observability(
                            target_fn.__name__, uid, cid, duration_ms, obs_status, obs_error_code
                        )
                return _finalize_tool_result(
                    res,
                    uid=uid,
                    cid=cid,
                    meta_dict=meta_dict,
                    is_nested=is_nested,
                    tool_name=target_fn.__name__,
                )

        wrapper.__signature__ = exposed_sig
        wrapper.__echo_response_schema__ = response_schema
        wrapper.__echo_pack_id__ = resolved_pack
        wrapper.__echo_on_demand__ = effective_on_demand
        return wrapper

    if func is not None and callable(func):
        return _decorate(func)
    return _decorate


def _extract_tool_obs_status(res: Any, *, blocked: bool = False) -> Tuple[str, str]:
    """Extrait (status, error_code) d'un retour outil sans exposer le payload."""
    if blocked:
        return ("blocked", "channel_forbidden")
    parsed = res
    if isinstance(res, str) and res.lstrip().startswith("{"):
        try:
            parsed = json.loads(res)
        except Exception:
            return ("ok", "")
    if isinstance(parsed, dict):
        st = parsed.get("status")
        if isinstance(st, dict):
            if st.get("status") == "error":
                return ("error", str(st.get("error_code", "") or ""))
        elif st == "error":
            return ("error", str(parsed.get("error_code", "") or ""))
    return ("ok", "")


def _record_tool_observability(
    tool_name: str,
    uid: Optional[str],
    cid: Optional[str],
    duration_ms: int,
    status: str,
    error_code: str,
) -> None:
    """Émet télémétrie outil et audit immuable (outils sensibles) en fail-safe sans arguments."""
    try:
        from echo_telemetry import record_telemetry_event

        record_telemetry_event(
            kind="tool_call",
            tool_name=tool_name,
            user_id=uid or "",
            chat_id=cid or "",
            duration_ms=duration_ms,
            status=status,
            error_code=error_code,
        )
    except Exception:
        pass
    try:
        from echo_constants import is_audit_sensitive_tool

        if is_audit_sensitive_tool(tool_name):
            from echo_audit import record_audit_event

            record_audit_event(
                event_type="tool.sensitive.exec",
                service="echo-webui",
                actor_id=uid or "",
                resource=tool_name,
                action="execute",
                outcome="denied" if status == "blocked" else ("error" if status == "error" else "ok"),
                meta={"duration_ms": duration_ms, "error_code": error_code},
                chat_id=cid or "",
            )
    except Exception:
        pass

def resolve_model_policy(metadata: dict, user_id: str = None) -> tuple:
    """
    Résout la politique modèle depuis __metadata__ (injecté par le Pipe).
    Fallback : lecture identity.db si absent de metadata (OWUI ne propage pas __metadata__ du pipe aux outils).
    Retourne (mode, plafond_key).
    - mode "fixed" + plafond = modèle forcé
    - mode "auto" + plafond = choix libre jusqu'au plafond
    """
    selection = (metadata or {}).get("_echo_model_policy") or (metadata or {}).get("echo_model_policy")

    # Fallback SQLite (echo_settings) si absent de metadata
    if not selection and user_id:
        try:
            state = EchoStateManager(user_id=user_id)
            selection = state.get_setting("model_policy")
        except Exception:
            pass

    mode_norm, model_key = parse_model_policy(selection or "AUTO:MODEL_ATHENA")
    if mode_norm == "MANUAL":
        return ("fixed", model_key)
    return ("auto", model_key)

def clamp_model(requested: str, metadata: dict, user_id: str = None) -> str:
    """
    Applique la politique du Pipe sur un modèle demandé par un outil.
    Mode fixé → retourne le modèle fixé (ignore la demande).
    Mode auto → min(demandé, plafond).
    Fallback SQLite si la politique est absente de metadata.
    """
    # user_id depuis metadata si non fourni
    uid = user_id or (metadata or {}).get("user_id")
    mode, ceiling = resolve_model_policy(metadata, user_id=uid)
    if mode == "fixed":
        return ceiling
    requested_clean = (parse_model_thinking_spec(requested)[0] or requested) if isinstance(requested, str) else requested
    req_level = ECHO_MODELS_REGISTRY.get(requested_clean, {}).get("hierarchy")
    ceil_level = ECHO_MODELS_REGISTRY.get(ceiling, {}).get("hierarchy")
    req_level = req_level if req_level is not None else -1
    ceil_level = ceil_level if ceil_level is not None else -1
    return ceiling if req_level > ceil_level else requested_clean

def unbox_tool_output(name: str, content: Any, model_id: str, model_origin: str = "unknown", call_id: str = None) -> List[Dict]:
    if isinstance(content, str):
        try:
            # Priorité JSON standard (null/true/false) issu du stockage Open WebUI
            content = orjson.loads(content)
        except Exception:
            try:
                # Repli historique Python sécurisé (ast) pour gérer les guillemets simples du stockage SQL
                content = ast.literal_eval(content)
            except Exception:
                # Échec total de lecture : marquage comme donnée non structurée
                content = {"text": str(content), "status": {"status": "unstructured_data"}}
    
    if not isinstance(content, dict):
        content = {"text": str(content), "status": {"status": "error_format"}}
    
    text_body = content.get("text", "")
    status_meta = content.get("status", {"status": "success"})
    rich_multiparts = content.get("echo_tool_multiparts", [])
    aec_events = content.get("aec_events")

    # Protection vitale contre les valeurs scalaires renvoyées par des outils/API externes
    if not isinstance(status_meta, dict):
        status_meta = {"status": status_meta}

    response_dict = status_meta.copy()
    
    # SÉGRÉGATION 100% SAFE POUR L'API : L'AEC est injecté dans une clé XML explicite
    if aec_events:
        response_dict["AEC_evenement_systeme"] = aec_events

    if text_body:
        response_dict["result"] = resolve_placeholders(text_body, model_id, model_origin)
    else:
        # Si aucun 'text' explicite n'existe, on s'assure que le Modèle reçoive le payload brut (ex: "id" de l'automation)
        payload = {k: v for k, v in content.items() if k not in ["text", "status", "echo_tool_multiparts", "aec_events", "error"]}
        if payload:
            response_dict["result"] = json.dumps(payload, ensure_ascii=False)

    func_resp_part = {
        "functionResponse": {
            "name": name,
            "response": response_dict
        }
    }

    if call_id:
        func_resp_part["functionResponse"]["id"] = call_id

    final_parts = [func_resp_part]
    for mp in rich_multiparts:
        if not isinstance(mp, dict):
            continue
        m_type = mp.get("type")
        if m_type == "media" and mp.get("data"):
            final_parts.append({
                "inlineData": {
                    "mimeType": mp.get("mime_type", "image/png"),
                    "data": mp["data"]
                }
            })
    return final_parts


def inspect_tools_pack_registry(
    tools_dict: Optional[Dict],
) -> Dict[str, Any]:
    """Inspecte les métadonnées de pack et d'activation sur tools_dict."""
    tool_meta: Dict[str, Dict[str, Any]] = {}
    activatable_packs: Dict[str, List[str]] = {}
    tool_to_pack: Dict[str, str] = {}
    if not isinstance(tools_dict, dict):
        return {
            "tool_meta": tool_meta,
            "activatable_packs": activatable_packs,
            "tool_to_pack": tool_to_pack,
        }
    for fn_name, entry in tools_dict.items():
        fn_obj = entry.get("callable") if isinstance(entry, dict) else None
        pack_id = getattr(fn_obj, "__echo_pack_id__", None)
        on_demand = bool(getattr(fn_obj, "__echo_on_demand__", False))
        tool_meta[fn_name] = {
            "pack_id": pack_id,
            "on_demand": on_demand,
        }
        if isinstance(pack_id, str) and pack_id in ECHO_TOOL_PACKS:
            tool_to_pack[fn_name] = pack_id
            if on_demand is True:
                activatable_packs.setdefault(pack_id, []).append(fn_name)
    return {
        "tool_meta": tool_meta,
        "activatable_packs": activatable_packs,
        "tool_to_pack": tool_to_pack,
    }


def parse_active_tool_packs(raw_value: Optional[Any]) -> List[str]:
    """Normalise et déduplique la liste ordonnée des packs actifs valides."""
    if raw_value is None:
        return []
    data = raw_value
    if isinstance(raw_value, str):
        text = raw_value.strip()
        if not text:
            return []
        try:
            data = orjson.loads(text)
        except Exception:
            return []
    if not isinstance(data, (list, tuple)):
        return []
    result: List[str] = []
    seen: Set[str] = set()
    for item in data:
        if (
            isinstance(item, str)
            and item in ECHO_TOOL_PACKS
            and item not in seen
        ):
            seen.add(item)
            result.append(item)
    return result


def filter_tools_by_active_packs(
    raw_tools: Optional[List[Dict]],
    tools_dict: Optional[Dict],
    active_packs: Optional[List[str]],
) -> Optional[List[Dict]]:
    """Filtre les outils on-demand tout en préservant l'ordre KV-Cache."""
    if not raw_tools or not tools_dict:
        return raw_tools
    tool_meta = inspect_tools_pack_registry(tools_dict)["tool_meta"]
    ordered_active: List[str] = []
    seen_packs: Set[str] = set()
    for pid in active_packs or []:
        if isinstance(pid, str) and pid not in seen_packs:
            seen_packs.add(pid)
            ordered_active.append(pid)
    initial_items: List[Dict] = []
    by_pack: Dict[str, List[Dict]] = {}
    for item in raw_tools:
        fn_name = (item.get("function") or {}).get("name") or item.get("name")
        meta = tool_meta.get(fn_name)
        if meta is None or not meta.get("on_demand"):
            initial_items.append(item)
        else:
            pid = meta.get("pack_id")
            if pid in seen_packs:
                by_pack.setdefault(pid, []).append(item)
    return initial_items + [
        t for pid in ordered_active for t in by_pack.get(pid, [])
    ]


def convert_owui_tools(
    tools: Optional[List[Dict]],
    model_policy: str = "AUTO:MODEL_APOLLO",
    tools_dict: Optional[Dict] = None,
    active_packs: Optional[List[str]] = None,
) -> Optional[List[Dict]]:
    """
    Convertit les specs OWUI → format Gemini.
    Filtre dynamiquement les enum des paramètres modèle selon la politique cognitive active.
    """
    if not tools: return None
    tools = filter_tools_for_channel(tools, ECHO_CHANNEL_CONTEXT.get())
    if not tools: return None
    mode_norm, _ = parse_model_policy(model_policy)
    allowed_models = get_allowed_models(model_policy)
    allowed_set = set(allowed_models)

    funcs = []
    for t in tools:
        if t.get("type") == "function":
            f = t.get("function", {})
            params = copy.deepcopy(f.get("parameters", {"type": "object", "properties": {}}))

            # Filtrage dynamique : tout paramètre dont l'enum est un sous-ensemble de MODEL_ENUM_REFERENCE ou ECHO_MODEL_THINKING_SET
            for prop_name, prop_val in params.get("properties", {}).items():
                if "enum" in prop_val:
                    enum_set = set(prop_val["enum"])
                    if enum_set.issubset(MODEL_ENUM_REFERENCE):
                        if mode_norm == "MANUAL":
                            prop_val["enum"] = list(allowed_models)
                        elif prop_name in ("critic_model", "synthesis_model"):
                            capped = [m for m in allowed_models if m != "MODEL_ATHENA" and m in enum_set]
                            prop_val["enum"] = capped or list(allowed_models)
                        else:
                            filtered = [m for m in allowed_models if m in enum_set]
                            prop_val["enum"] = filtered or list(allowed_models)
                    elif enum_set and enum_set.issubset(ECHO_MODEL_THINKING_SET):
                        fallback_enum = [c for c in ECHO_MODEL_THINKING_ENUM if c.split(":", 1)[0] in allowed_set]
                        if mode_norm == "MANUAL":
                            prop_val["enum"] = fallback_enum
                        elif prop_name in ("critic_model", "synthesis_model"):
                            capped = [
                                c for c in ECHO_MODEL_THINKING_ENUM
                                if c.split(":", 1)[0] in allowed_set
                                and c.split(":", 1)[0] != "MODEL_ATHENA"
                                and c in enum_set
                            ]
                            prop_val["enum"] = capped or fallback_enum
                        else:
                            filtered = [
                                c for c in ECHO_MODEL_THINKING_ENUM
                                if c.split(":", 1)[0] in allowed_set and c in enum_set
                            ]
                            prop_val["enum"] = filtered or fallback_enum

            funcs.append({
                "name": f.get("name"),
                "description": f.get("description", ""),
                "parameters": params
            })
    if tools_dict is not None and any(
        fn.get("name") == ECHO_ACTIVATE_TOOL_PACKS_NAME for fn in funcs
    ):
        eff_tools = filter_tools_for_channel(
            tools_dict, ECHO_CHANNEL_CONTEXT.get()
        )
        activatable = inspect_tools_pack_registry(eff_tools)[
            "activatable_packs"
        ]
        if not activatable:
            funcs = [
                fn
                for fn in funcs
                if fn.get("name") != ECHO_ACTIVATE_TOOL_PACKS_NAME
            ]
        else:
            sorted_pids = sorted(activatable.keys())
            active_set = set(active_packs or [])
            catalog_lines = "\n".join(
                f"- {pid}: {ECHO_TOOL_PACKS[pid]['description']}"
                + (" [actif]" if pid in active_set else "")
                for pid in sorted_pids
            )
            pack_desc = (
                "Identifiants des packs à activer (append-only) :\n"
                + catalog_lines
            )
            for func_decl in funcs:
                if func_decl.get("name") == ECHO_ACTIVATE_TOOL_PACKS_NAME:
                    params_obj = func_decl.setdefault("parameters", {})
                    props_obj = params_obj.setdefault("properties", {})
                    pack_prop = props_obj.setdefault(
                        "pack_ids",
                        {"type": "array", "items": {"type": "string"}},
                    )
                    items_obj = pack_prop.setdefault(
                        "items", {"type": "string"}
                    )
                    items_obj["enum"] = sorted_pids
                    pack_prop["description"] = pack_desc
    return [{"functionDeclarations": funcs}] if funcs else None


def build_adapt_cognition_decl(
    menu_escalade: List[str],
    *,
    can_boost_current: bool = False,
    can_boost_target: bool = False,
    include_thinking: bool = True,
) -> Optional[Dict[str, Any]]:
    """Construit la déclaration Gemini SSOT de l'outil synthétique `adapt_cognition`."""
    eff_boost_cur = bool(include_thinking and can_boost_current)
    eff_boost_tgt = bool(include_thinking and can_boost_target)
    if not menu_escalade and not eff_boost_cur:
        return None

    if include_thinking:
        desc_ncl = (
            "Exécute une adaptation cognitive dynamique selon le Protocole PCD.\n"
            "Règles opératoires impératives :\n"
            "1) Exclusivité d'appel : Cet outil DOIT être l'unique appel d'outil du tour. "
            "Il est ABSOLUMENT INTERDIT de l'émettre en parallèle d'un autre outil ; "
            "tout appel parallèle est annulé et DOIT être réémis après la transition."
        )
        if eff_boost_cur:
            desc_ncl += (
                "\n2) Mode d'adaptation : Le Modèle DOIT renseigner `target_model` (changement de moteur) "
                "et/ou `thinking='boost'` (surcroît ponctuel d'effort de réflexion sur le tour courant). "
                "La combinaison `target_model` + `thinking='boost'` est autorisée en un seul appel lorsque la tâche "
                "exige d'emblée un palier supérieur et un effort accru. "
                "Un changement de moteur sans `thinking='boost'` réinitialise l'effort au niveau nominal du moteur "
                "cible (annulant tout boost précédent)."
                "\n3) Portée de `thinking='boost'` : Actif exclusivement sur le tour Utilisateur courant "
                "(sous-tours d'outils inclus), avec retour automatique à l'effort nominal au tour Utilisateur suivant. "
                "Il est ABSOLUMENT INTERDIT d'appeler `adapt_cognition` sur le même moteur pour redescendre l'effort."
            )
        elif eff_boost_tgt:
            desc_ncl += (
                "\n2) Mode d'adaptation : le moteur actif ne dispose pas d'option de boost supplémentaire ; "
                "le Modèle DOIT renseigner `target_model` et PEUT combiner `thinking='boost'` en un seul appel "
                "lorsque la tâche exige d'emblée un palier supérieur et un effort accru. "
                "Un changement de moteur sans `thinking='boost'` applique l'effort nominal du moteur cible "
                "(annulant tout boost précédent)."
                "\n3) Portée de `thinking='boost'` : Actif exclusivement sur le tour Utilisateur courant "
                "(sous-tours d'outils inclus), avec retour automatique à l'effort nominal au tour Utilisateur suivant. "
                "Il est ABSOLUMENT INTERDIT d'appeler `adapt_cognition` sur le même moteur pour redescendre l'effort."
            )
    else:
        desc_ncl = (
            "Exécute un changement de moteur cognitif selon le Protocole PCD.\n"
            "Exclusivité d'appel : Cet outil DOIT être l'unique appel d'outil du tour. "
            "Il est ABSOLUMENT INTERDIT de l'émettre en parallèle d'un autre outil ; "
            "tout appel parallèle est annulé et DOIT être réémis après la transition."
        )

    props_ncl: Dict[str, Any] = {}
    if menu_escalade:
        props_ncl["target_model"] = {
            "type": "string",
            "enum": list(menu_escalade),
            "description": (
                "Moteur cognitif cible (le moteur actif est exclu). "
                "Optionnel uniquement si `thinking='boost'` est demandé sur le moteur actif."
                if eff_boost_cur else
                "Moteur cognitif cible requis (le moteur actif est exclu)."
            ),
        }
    if eff_boost_cur or eff_boost_tgt:
        props_ncl["thinking"] = {
            "type": "string",
            "enum": ["default", "boost"] if menu_escalade else ["boost"],
            "description": (
                "Effort de réflexion pour le tour Utilisateur courant uniquement (sous-tours d'outils inclus) : "
                "'default' = effort nominal du moteur cible (annule tout boost précédent lors d'un changement de "
                "moteur) ; 'boost' = surcroît ponctuel d'effort de réflexion sur le tour courant (coût et latence "
                "accrus, combinable avec `target_model` en un seul appel). Retour automatique au nominal au tour "
                "Utilisateur suivant ; interdit sur le même moteur pour redescendre l'effort."
            ),
        }
    props_ncl["transition_plan"] = {
        "type": "string",
        "description": (
            "Plan de relais Markdown à haut SNR transmis à l'étape cognitive suivante. "
            "DOIT structurer : 1) Objectif, 2) État courant et acquis, "
            "3) Stratégie d'action immédiate, 4) Contraintes."
        ),
    }

    if menu_escalade and not eff_boost_cur:
        req_fields = ["target_model", "transition_plan"]
    elif menu_escalade and eff_boost_cur:
        req_fields = ["transition_plan"]
    else:
        req_fields = ["thinking", "transition_plan"]

    return {
        "name": ECHO_COGNITIVE_TOOL_NAME,
        "description": desc_ncl,
        "parameters": {
            "type": "object",
            "properties": props_ncl,
            "required": req_fields,
        },
    }


class TurnDict(dict):
    """Tour conversationnel compatible dict et itérable sur ses messages."""
    def __iter__(self):
        return iter(self.get("messages", []))

    def __getitem__(self, key):
        if isinstance(key, int):
            return self.get("messages", [])[key]
        return super().__getitem__(key)


def compute_context_thresholds(max_ctx: int, overhead_tokens: int = 0) -> dict[str, int]:
    """Calcule les seuils contextuels et le budget conversationnel utile pour une fenêtre donnée."""
    eff_max = max(0, int(max_ctx or 0))
    overhead = max(0, int(overhead_tokens or 0))
    if eff_max <= 0:
        return {
            "max_ctx": 0,
            "overhead_tokens": overhead,
            "min_output_reserve": 0,
            "refusal_limit": 0,
            "truncate_limit": 0,
            "warning_limit": 0,
            "usable_budget": 0,
        }
    min_output_reserve = min(4096, max(1024, int(eff_max * 0.10)))
    refusal_limit = min(int(eff_max * CONTEXT_REFUSAL_THRESHOLD), max(0, eff_max - min_output_reserve))
    truncate_limit = min(int(eff_max * CONTEXT_TRUNCATE_THRESHOLD), int(refusal_limit * 0.95))
    warning_limit = min(int(eff_max * CONTEXT_WARNING_THRESHOLD), int(truncate_limit * 0.90))
    usable_budget = max(0, eff_max - overhead - min_output_reserve)
    return {
        "max_ctx": eff_max,
        "overhead_tokens": overhead,
        "min_output_reserve": min_output_reserve,
        "refusal_limit": refusal_limit,
        "truncate_limit": truncate_limit,
        "warning_limit": warning_limit,
        "usable_budget": usable_budget,
    }


def _extract_explicit_overhead(
    overhead_tokens: Optional[int],
    last_stats: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    """Retourne un overhead explicite (>= 0, hors bool) depuis l'argument ou last_stats."""
    if isinstance(overhead_tokens, int) and not isinstance(overhead_tokens, bool) and overhead_tokens >= 0:
        return overhead_tokens
    if isinstance(last_stats, dict):
        raw_ov = last_stats.get("overhead_tokens")
        if isinstance(raw_ov, int) and not isinstance(raw_ov, bool) and raw_ov >= 0:
            return raw_ov
    return None


class EchoCompactionEngine:
    """
    Moteur de Compaction Contextuelle In-Place piloté en pourcentages de ECHO_MAX_CONTEXT_SIZE.
    Décompose l'enveloppe cible (ex: 20% de CONTEXT_MAX = 209 715 tokens) en :
    - Part compressée HEAD : ex. 31.25% de 20% = 6.25% de CONTEXT_MAX (65 535 tokens max budget, plafonné à maxOutputTokens=65536 API)
    - Part gardée intacte TAIL : 1 - COMPACTION_COMPRESSED_SHARE_PCT (ex. 68.75% de 20% = 13.75% de CONTEXT_MAX, ~144 179 tokens max budget)
    Sans troncature des messages entrants ni retrait des balises <artifact id="AEC_...">.
    """

    SYNTHETIC_IMAGE_MARKER = "Here are the images from the tool results above. Please analyze them."
    GEMINI_MAX_OUTPUT_TOKENS = 65536

    @staticmethod
    def extract_active_branch(
        chat_dict: Any, current_message_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Reconstruit la branche active complète de messages jusqu'à history.currentId."""
        if not isinstance(chat_dict, dict):
            return []
        history = (
            chat_dict.get("history")
            if isinstance(chat_dict.get("history"), dict)
            else {}
        )
        messages_map = (
            history.get("messages")
            if isinstance(history.get("messages"), dict)
            else {}
        )
        curr_id = current_message_id or history.get("currentId")

        if messages_map and curr_id and curr_id in messages_map:
            chain = []
            visited = set()
            curr = curr_id
            while curr and curr in messages_map and curr not in visited:
                visited.add(curr)
                node = messages_map[curr]
                if isinstance(node, dict):
                    if (
                        node.get("role") == "assistant"
                        and not node.get("content")
                        and not node.get("output")
                    ):
                        curr = node.get("parentId")
                        continue
                    chain.append({**node, "id": node.get("id") or curr})
                    curr = node.get("parentId")
                else:
                    break
            chain.reverse()
            if chain:
                return chain

        db_msgs = chat_dict.get("messages")
        if isinstance(db_msgs, list) and db_msgs:
            return db_msgs
        return []

    @classmethod
    async def load_active_branch_messages(
        cls,
        chat_id: str,
    ) -> Optional[List[Dict[str, Any]]]:
        """Charge de manière asynchrone/hybride la branche active de messages depuis echo_host_store."""
        try:
            from echo_host_store import (
                HostChatMessages as ChatMessages,
                HostChats as Chats,
            )

            if ChatMessages is not None and hasattr(ChatMessages, "get_messages_map_by_chat_id"):
                try:
                    meta_row = None
                    if hasattr(Chats, "get_chat_metadata_by_id"):
                        meta_res = Chats.get_chat_metadata_by_id(chat_id)
                        meta_row = await meta_res if inspect.isawaitable(meta_res) else meta_res
                    msgs_res = ChatMessages.get_messages_map_by_chat_id(chat_id)
                    msgs_map = await msgs_res if inspect.isawaitable(msgs_res) else msgs_res
                    if isinstance(msgs_map, dict) and msgs_map:
                        curr_id = getattr(meta_row, "current_message_id", None)
                        return cls.extract_active_branch(
                            {"history": {"messages": msgs_map, "currentId": curr_id}},
                            curr_id,
                        )
                except Exception:
                    pass

            res = Chats.get_chat_by_id(chat_id)
            chat_record = await res if inspect.isawaitable(res) else res
            if chat_record and isinstance(getattr(chat_record, "chat", None), dict):
                curr_id = getattr(chat_record, "current_message_id", None)
                branch = cls.extract_active_branch(chat_record.chat, curr_id)
                if branch:
                    return branch
        except Exception:
            pass
        return None

    @classmethod
    async def load_active_branch_ids(cls, chat_id: str) -> List[str]:
        """Retourne la liste ordonnée des message_id de la branche active dans Open WebUI."""
        if not chat_id:
            return []
        branch = await cls.load_active_branch_messages(chat_id) or []
        return [
            str(m.get("id"))
            for m in branch
            if isinstance(m, dict) and m.get("id")
        ]

    @classmethod
    def is_real_user_turn(cls, msg: Dict[str, Any]) -> bool:
        """Détermine si un message 'user' est un vrai tour utilisateur (ignore les messages synthétiques d'images d'outils)."""
        if msg.get("role") != "user":
            return False
        content = msg.get("content", "")
        if isinstance(content, str) and cls.SYNTHETIC_IMAGE_MARKER in content:
            return False
        if isinstance(content, list):
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "text"
                    and cls.SYNTHETIC_IMAGE_MARKER in item.get("text", "")
                ):
                    return False
        return True

    @classmethod
    def _estimate_message_tokens(
        cls, msg: Dict[str, Any], state_mgr: Optional[EchoStateManager] = None
    ) -> int:
        """Estime les tokens réels d'un message (via son Shadow SQLite ou hors pensées)."""
        msg_id = msg.get("id")
        shadow_toks = 0
        if state_mgr is not None and msg_id:
            shadow = state_mgr.get_shadow(str(msg_id))
            if shadow:
                shadow_toks = estimate_token_size(shadow)
        content = msg.get("content", "")
        if isinstance(content, str):
            clean_c, _ = split_thought_process(content)
            toks = estimate_token_size(clean_c)
        else:
            toks = estimate_token_size(content)
        if msg.get("tool_calls"):
            toks += estimate_token_size(msg["tool_calls"])
        output = msg.get("output")
        if isinstance(output, list):
            for item in output:
                if isinstance(item, dict) and item.get("type") in (
                    "function_call",
                    "function_call_output",
                ):
                    toks += estimate_token_size(item)
        return max(shadow_toks, toks)

    @classmethod
    def split_into_turns(
        cls,
        messages: List[Dict[str, Any]],
        state_mgr: Optional[EchoStateManager] = None,
        break_on_ids: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Découpe une liste linéaire de messages (hors 'system') en tours logiques complets.
        Chaque tour débute par un vrai message 'user' et inclut toutes les réponses 'assistant'/'tool'
        subséquentes jusqu'au prochain vrai message 'user'.
        """
        turns: List[Dict[str, Any]] = []
        current_turn: Optional[Dict[str, Any]] = None

        for idx, msg in enumerate(messages):
            role = msg.get("role")
            if role == "system":
                continue
            if cls.is_real_user_turn(msg):
                if current_turn is not None:
                    if (
                        any(not cls.is_real_user_turn(m) for m in current_turn["messages"])
                        or (break_on_ids is not None and str(msg.get("id") or "") in break_on_ids)
                    ):
                        turns.append(current_turn)
                        current_turn = TurnDict({
                            "turn_idx": len(turns),
                            "start_msg_idx": idx,
                            "user_msg_id": msg.get("id"),
                            "messages": [msg],
                            "tokens_est": 0,
                        })
                    else:
                        current_turn["messages"].append(msg)
                else:
                    current_turn = TurnDict({
                        "turn_idx": len(turns),
                        "start_msg_idx": idx,
                        "user_msg_id": msg.get("id"),
                        "messages": [msg],
                        "tokens_est": 0,
                    })
            else:
                if current_turn is not None:
                    current_turn["messages"].append(msg)

        if current_turn is not None:
            turns.append(current_turn)

        for t in turns:
            t["tokens_est"] = sum(
                cls._estimate_message_tokens(m, state_mgr) for m in t["messages"]
            )
        return turns

    @classmethod
    def resolve_pivot_turn_index(
        cls,
        turns: List[Dict[str, Any]],
        checkpoint: Optional[Dict[str, Any]],
    ) -> int:
        """Résout l'indice du premier tour de TAIL par ancrage UUID (pivot_msg_id puis tail_anchor_ids)."""
        if not checkpoint or not isinstance(checkpoint, dict) or not turns:
            return 0
        pivot_msg_id = checkpoint.get("pivot_msg_id")
        if pivot_msg_id:
            s_piv = str(pivot_msg_id)
            for t_idx, t in enumerate(turns):
                if any(cls.is_real_user_turn(m) and str(m.get("id") or "") == s_piv for m in t["messages"]):
                    return t_idx
        tail_anchors = checkpoint.get("tail_anchor_ids")
        if isinstance(tail_anchors, list) and tail_anchors:
            for aid in tail_anchors:
                if not aid:
                    continue
                s_aid = str(aid)
                for t_idx, t in enumerate(turns):
                    if any(cls.is_real_user_turn(m) and str(m.get("id") or "") == s_aid for m in t["messages"]):
                        return t_idx

        # Lorsque pivot_msg_id et tail_anchor_ids ne correspondent à aucun tour dans turns
        head_last_id = checkpoint.get("head_last_msg_id")
        if head_last_id is not None:
            s_head = str(head_last_id)
            for t_idx, t in enumerate(turns):
                if any(cls.is_real_user_turn(m) and str(m.get("id") or "") == s_head for m in t["messages"]):
                    return t_idx + 1
            return 0

        if isinstance(tail_anchors, list) and tail_anchors:
            if len(turns) < int(checkpoint.get("pivot_turn_idx", 0)):
                return 0
            return len(turns)

        return min(max(0, int(checkpoint.get("pivot_turn_idx", 0))), len(turns))

    @staticmethod
    def resolve_max_context_tokens(
        user_id: str,
        chat_id: Optional[str] = None,
        logical_model_key: Optional[str] = None,
    ) -> int:
        try:
            from engines import EchoEngineRouter

            eff_model = logical_model_key
            if not eff_model:
                from echo_ui import EchoUI

                eff_model = EchoUI._resolve_effective_model_key(
                    user_id, chat_id, None, default="MODEL_PROMETHEUS"
                )
            max_in, _ = EchoEngineRouter().get_context_limits(
                user_id, eff_model, chat_id=chat_id
            )
            if isinstance(max_in, int) and max_in > 0:
                return max_in
        except Exception:
            pass
        return ECHO_MAX_CONTEXT_SIZE

    @classmethod
    def compute_adaptive_pivot(
        cls,
        turns: List[Dict[str, Any]],
        existing_checkpoint: Optional[Dict[str, Any]] = None,
        target_context_pct: Optional[float] = None,
        compressed_share_pct: Optional[float] = None,
        kept_share_pct: Optional[float] = None,
        incoming_user_tokens: int = 0,
        lang: Optional[str] = None,
        max_context_tokens: Optional[int] = None,
        overhead_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Calcule le pivot de compaction selon les pourcentages de ECHO_MAX_CONTEXT_SIZE :
        - Enveloppe cible totale = ECHO_MAX_CONTEXT_SIZE * target_context_pct (ex: 20% = 209 715 tokens)
        - Lorsque overhead_tokens est fourni explicitement, le calcul s'ancre sur usable_budget
          (court-circuit si usable_budget < 4096, plancher cible 4096 tokens).
        - Part compressée HEAD = compressed_share_pct (ex: 31.25% de 20% = 6.25% de CONTEXT_MAX = 65 535 tokens)
        - Part gardée intacte TAIL = 1 - compressed_share_pct (ex: 68.75% de 20% = 13.75% de CONTEXT_MAX = ~144 179 tokens)
        Au moins 1 tour non-compressé (le plus ancien) est systématiquement intégré dans HEAD.
        """
        t_pct = float(
            target_context_pct if target_context_pct is not None else COMPACTION_TARGET_CONTEXT_PCT
        )
        raw_c_share = float(
            compressed_share_pct
            if compressed_share_pct is not None
            else COMPACTION_COMPRESSED_SHARE_PCT
        )
        # Dérivation fonctionnelle stricte de kept_share via 1 - c_share (helper SSOT)
        c_share, k_share = get_compaction_shares(raw_c_share)

        ctx_limit = (
            max_context_tokens
            if (isinstance(max_context_tokens, int) and max_context_tokens > 0)
            else ECHO_MAX_CONTEXT_SIZE
        )
        total_turns = len(turns)
        explicit_overhead = _extract_explicit_overhead(overhead_tokens)
        if explicit_overhead is not None:
            thresholds = compute_context_thresholds(ctx_limit, explicit_overhead)
            usable_budget = thresholds["usable_budget"]
            if usable_budget < 4096:
                return {
                    "eligible": False,
                    "reason": "usable_budget_too_small",
                    "total_turns": total_turns,
                    "usable_budget": usable_budget,
                    "overhead_tokens": explicit_overhead,
                }
            target_total_tokens = max(4096, int(usable_budget * t_pct))
        else:
            usable_budget = compute_context_thresholds(
                ctx_limit, min(ECHO_BASELINE_OVERHEAD_ESTIMATE, int(ctx_limit * 0.15))
            )["usable_budget"]
            target_total_tokens = int(ctx_limit * t_pct)

        compressed_budget_tokens = int(target_total_tokens * c_share)
        kept_budget_tokens = max(
            0, int(target_total_tokens * k_share) - max(0, int(incoming_user_tokens))
        )

        old_pivot_idx = cls.resolve_pivot_turn_index(turns, existing_checkpoint)
        uncompacted_count = total_turns - old_pivot_idx

        if uncompacted_count < COMPACTION_MIN_TURNS_REQUIRED:
            return {
                "eligible": False,
                "reason": echo_i18n.t(
                    "echo.lib.core.compaction_no_new_turns",
                    lang,
                    total_turns=total_turns,
                    old_pivot_idx=old_pivot_idx,
                    min_required=COMPACTION_MIN_TURNS_REQUIRED,
                ),
                "total_turns": total_turns,
            }

        uncompacted_tokens = sum(int(t.get("tokens_est", 0)) for t in turns[old_pivot_idx:])
        if existing_checkpoint and uncompacted_tokens <= kept_budget_tokens:
            return {
                "eligible": False,
                "reason": echo_i18n.t(
                    "echo.lib.core.compaction_budget_ok",
                    lang,
                    uncompacted_tokens=uncompacted_tokens,
                    kept_budget_tokens=kept_budget_tokens,
                ),
                "total_turns": total_turns,
            }

        # Remplissage de TAIL à rebours depuis le tour le plus récent,
        # en laissant obligatoirement au moins turns[old_pivot_idx] dans HEAD.
        tail_tokens = 0
        keep_turns = 0
        for idx in range(total_turns - 1, old_pivot_idx, -1):
            t_tok = int(turns[idx].get("tokens_est", 0))
            if tail_tokens + t_tok <= kept_budget_tokens:
                tail_tokens += t_tok
                keep_turns += 1
            else:
                break

        new_pivot_idx = total_turns - keep_turns
        delta_turns = turns[old_pivot_idx:new_pivot_idx]
        pivot_msg_id = (
            turns[new_pivot_idx]["user_msg_id"] if new_pivot_idx < total_turns else None
        )
        head_last_msg_id = (
            str(delta_turns[-1]["user_msg_id"])
            if (delta_turns and delta_turns[-1].get("user_msg_id"))
            else (existing_checkpoint or {}).get("head_last_msg_id")
        )

        return {
            "eligible": len(delta_turns) > 0,
            "total_turns": total_turns,
            "old_pivot_turn_idx": old_pivot_idx,
            "new_pivot_turn_idx": new_pivot_idx,
            "pivot_msg_id": pivot_msg_id,
            "head_last_msg_id": head_last_msg_id,
            "tail_anchor_ids": [str(t["user_msg_id"]) for t in turns[new_pivot_idx:] if t.get("user_msg_id")],
            "keep_recent_turns": keep_turns,
            "tail_tokens_est": tail_tokens,
            "delta_turns": delta_turns,
            "delta_turns_count": len(delta_turns),
            "target_total_tokens": target_total_tokens,
            "compressed_budget_tokens": compressed_budget_tokens,
            "kept_budget_tokens": kept_budget_tokens,
        }

    @classmethod
    def format_turns_for_distillation(
        cls,
        turns_slice: List[Dict[str, Any]],
        state_mgr: Optional[EchoStateManager] = None,
    ) -> str:
        """
        Sérialise les tours de HEAD pour le LLM de distillation :
        - ZÉRO troncature de caractères sur les messages ou résultats d'outils.
        - Conservation intégrale des balises <artifact id="AEC_...">.
        - Seuls les blobs binaires Base64 (data:...;base64,... / inline_data) sont remplacés par '[MÉDIA BINAIRE OMIS]'.
        """
        b64_pattern = re.compile(r"data:[^;]+;base64,[A-Za-z0-9+/=]+")
        blocks: List[str] = []

        for t in turns_slice:
            t_num = t["turn_idx"] + 1
            lines = [f"=== TOUR #{t_num} ==="]
            for m in t["messages"]:
                role = (m.get("role") or "unknown").upper()
                content = m.get("content", "")
                text_val = ""
                used_shadow = False
                if state_mgr is not None and m.get("role") == "user" and m.get("id"):
                    u_sh = state_mgr.get_shadow(str(m["id"]))
                    if isinstance(u_sh, list):
                        parts_txt = [
                            p.get("text", "")
                            for p in u_sh
                            if isinstance(p, dict) and "text" in p and not cls._is_perishable_aec_part(p)
                        ]
                        if parts_txt:
                            text_val = "\n".join(parts_txt)
                            used_shadow = True

                if not used_shadow:
                    if isinstance(content, list):
                        parts_txt = []
                        for item in content:
                            if isinstance(item, dict):
                                if item.get("type") == "text":
                                    parts_txt.append(item.get("text", ""))
                                elif item.get("type") == "image_url" or "inline_data" in item:
                                    parts_txt.append("[MÉDIA BINAIRE OMIS]")
                        text_val = "\n".join(parts_txt)
                    else:
                        text_val = str(content or "")

                text_val, _ = split_thought_process(text_val)
                text_val = b64_pattern.sub("[MÉDIA BINAIRE OMIS]", text_val).strip()

                tool_calls = m.get("tool_calls") or []
                if tool_calls:
                    tc_formatted = []
                    for tc in tool_calls:
                        if isinstance(tc, dict):
                            fn = tc.get("function", {})
                            tc_formatted.append(
                                f"{fn.get('name', 'tool')}({fn.get('arguments', '')})"
                            )
                    if tc_formatted:
                        lines.append(f"[{role} -> TOOL_CALLS]: {', '.join(tc_formatted)}")

                output_items = m.get("output")
                if isinstance(output_items, list):
                    for out_item in output_items:
                        if not isinstance(out_item, dict):
                            continue
                        otype = out_item.get("type")
                        if otype == "function_call":
                            lines.append(
                                f"[{role} -> FUNCTION_CALL]: {out_item.get('name', 'tool')}({out_item.get('arguments', '')})"
                            )
                        elif otype == "function_call_output":
                            out_val = b64_pattern.sub(
                                "[MÉDIA BINAIRE OMIS]", str(out_item.get("output", ""))
                            ).strip()
                            if out_val:
                                lines.append(f"[TOOL_OUTPUT]: {out_val}")

                if text_val:
                    lines.append(f"[{role}]: {text_val}")
            blocks.append("\n".join(lines))

        return "\n\n".join(blocks)

    @staticmethod
    def build_sqlite_resources_snapshot(user_id: str, chat_id: str) -> str:
        """Extrait un instantané déterministe du Registre Unifié SQLite (table echo_resources uniquement)."""
        if not user_id or not chat_id:
            return ""
        lines: List[str] = []
        try:
            state_mgr = EchoStateManager(user_id=user_id, chat_id=chat_id)
            resources = state_mgr.get_resources()
            filtered = [
                r for r in resources
                if isinstance(r, dict) and r.get("resource_type") not in ("aec_event", "aec_directive")
            ][:30]
            for r in filtered:
                rid = r.get("id", "")
                rname = r.get("name", "")
                rtype = r.get("resource_type", "")
                rst = r.get("status", "")
                spath = r.get("storage_path")
                pgoal = r.get("plan_goal")
                if not pgoal and r.get("metadata"):
                    try:
                        meta = orjson.loads(r["metadata"]) if isinstance(r["metadata"], str) else r["metadata"]
                        pgoal = meta.get("plan_goal")
                    except Exception:
                        pass
                loc = f" (`{spath}`)" if spath else ""
                goal_str = f" — Objectif: *{pgoal}*" if pgoal else ""
                lines.append(
                    f"- `{rid}` [{rtype}] : **{rname}**{loc} — Statut: `{rst}`{goal_str}"
                )
            try:
                import echo_tasks

                tasks_snapshot = echo_tasks.build_active_tasks_compaction_snapshot(user_id, chat_id)
                if tasks_snapshot:
                    if lines:
                        lines.append("")
                    lines.append(tasks_snapshot)
            except Exception as te:
                logger.warning(f"ECHO Compaction: Snapshot tâches partiel: {te}")
        except Exception as e:
            logger.warning(f"ECHO Compaction: Snapshot SQLite partiel: {e}")
        return "\n".join(lines)

    @classmethod
    def rehydrate_messages_metadata(
        cls,
        messages: List[Dict[str, Any]],
        branch_messages: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Réhydrate par tour logique les clés 'id' et 'updated_at' depuis branch_messages sur messages, et restaure user_message_id."""
        if not messages:
            return
        if branch_messages:
            p_turns = cls.split_into_turns(messages)
            b_turns = cls.split_into_turns(branch_messages)
            if len(b_turns) == len(p_turns):
                turn_pairs = zip(p_turns, b_turns)
            elif len(b_turns) < len(p_turns):
                turn_pairs = zip(p_turns[: len(b_turns)], b_turns)
            else:
                turn_pairs = zip(p_turns, b_turns[-len(p_turns):])

            for pt, bt in turn_pairs:
                p_users = [m for m in pt["messages"] if cls.is_real_user_turn(m)]
                b_users = [bm for bm in bt["messages"] if cls.is_real_user_turn(bm)]
                for pm, bm in zip(p_users, b_users):
                    if not pm.get("id") and bm.get("id"):
                        pm["id"] = bm["id"]
                    ts = bm.get("updated_at") or bm.get("timestamp")
                    if not pm.get("updated_at") and ts:
                        pm["updated_at"] = ts

                b_assts = [bm for bm in bt["messages"] if bm.get("role") == "assistant"]
                p_non_users = [m for m in pt["messages"] if not cls.is_real_user_turn(m)]
                p_assts_all = [m for m in p_non_users if m.get("role") in ("assistant", "model")]
                p_assts_text = [m for m in p_assts_all if not m.get("tool_calls")]
                if b_assts:
                    bm = b_assts[-1]
                    b_id = bm.get("id")
                    ts = bm.get("updated_at") or bm.get("timestamp")
                    for m in p_non_users:
                        if b_id:
                            m["_echo_turn_asst_id"] = b_id
                        if ts:
                            m["_echo_turn_asst_ts"] = ts
                    pm = p_assts_text[-1] if p_assts_text else (p_assts_all[-1] if p_assts_all else None)
                    if pm is not None:
                        if not pm.get("id") and b_id:
                            pm["id"] = b_id
                        if not pm.get("updated_at") and ts:
                            pm["updated_at"] = ts

        for m in messages:
            if isinstance(m, dict) and m.get("id") and m.get("role") == "user":
                meta = m.setdefault("metadata", {})
                if isinstance(meta, dict) and "user_message_id" not in meta:
                    meta["user_message_id"] = m["id"]

    PERISHABLE_AEC_IDS = (
        "AEC_modele",
        "AEC_identite",
        "AEC_temporalite",
        "AEC_horloge",
        "AEC_localisation",
    )

    @classmethod
    def _is_perishable_aec_part(cls, part: Dict[str, Any]) -> bool:
        if not isinstance(part, dict) or "text" not in part or len(part) != 1:
            return False
        txt = str(part.get("text") or "").strip()
        if not txt.startswith("<artifact") or not txt.endswith("</artifact>"):
            return False
        return any(f'id="{aid}"' in txt for aid in cls.PERISHABLE_AEC_IDS)

    @classmethod
    def _merge_parts_sequences(cls, sequences: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """Fusionne plusieurs listes de parts de messages user consécutifs."""
        if not sequences:
            return []
        if len(sequences) == 1:
            return list(sequences[0])

        last_seq = sequences[-1] or []
        fresh_headers = [
            p for p in last_seq
            if isinstance(p, dict) and cls._is_perishable_aec_part(p)
        ]

        re_req = re.compile(r"<REQUETE_UTILISATEUR>(.*?)</REQUETE_UTILISATEUR>", re.DOTALL)
        queries: List[str] = []
        substantial_parts: List[Dict[str, Any]] = []
        seen_keys: set = set()

        for seq in sequences:
            for p in (seq or []):
                if not isinstance(p, dict) or cls._is_perishable_aec_part(p):
                    continue
                txt = p.get("text")
                if isinstance(txt, str) and "<REQUETE_UTILISATEUR>" in txt:
                    for match in re_req.finditer(txt):
                        q_content = match.group(1).strip()
                        if q_content:
                            queries.append(q_content)
                    remainder = re_req.sub("", txt).strip()
                    if remainder:
                        p_rem = dict(p)
                        p_rem["text"] = remainder
                        try:
                            key = orjson.dumps(p_rem, option=orjson.OPT_SORT_KEYS)
                        except Exception:
                            key = repr(p_rem).encode("utf-8", errors="ignore")
                        if key not in seen_keys:
                            seen_keys.add(key)
                            substantial_parts.append(p_rem)
                else:
                    try:
                        key = orjson.dumps(p, option=orjson.OPT_SORT_KEYS)
                    except Exception:
                        key = repr(p).encode("utf-8", errors="ignore")
                    if key not in seen_keys:
                        seen_keys.add(key)
                        substantial_parts.append(p)

        merged: List[Dict[str, Any]] = list(fresh_headers) + list(substantial_parts)
        if queries:
            joined = "\n\n".join(queries)
            merged.append({"text": f"<REQUETE_UTILISATEUR>{joined}</REQUETE_UTILISATEUR>"})
        return merged

    @classmethod
    def merge_consecutive_user_parts(
        cls,
        prev_or_messages: Any,
        next_parts: Optional[List[Dict[str, Any]]] = None,
    ) -> Any:
        """
        Fusionne les tours user consécutifs.
        Supporte deux signatures :
        1. merge_consecutive_user_parts(messages: List[Dict]) -> List[Dict]
           Fusionne les messages Gemini/OWUI successifs ayant role == 'user'.
        2. merge_consecutive_user_parts(prev_parts: List[Dict], next_parts: List[Dict]) -> List[Dict]
           Fusionne directement deux listes de parts Gemini.
        """
        if next_parts is not None:
            return cls._merge_parts_sequences([prev_or_messages, next_parts])

        if not isinstance(prev_or_messages, list):
            return prev_or_messages

        is_msg_list = bool(prev_or_messages and isinstance(prev_or_messages[0], dict) and "role" in prev_or_messages[0])
        if not is_msg_list:
            return prev_or_messages

        merged_messages: List[Dict[str, Any]] = []
        user_group: List[Dict[str, Any]] = []

        def flush_user_group():
            nonlocal user_group
            if not user_group:
                return
            if len(user_group) == 1:
                merged_messages.append(user_group[0])
            else:
                all_ids = [m.get("_msg_id") or m.get("id") for m in user_group if m.get("_msg_id") or m.get("id")]
                last_id = all_ids[-1] if all_ids else None
                parts_seq = [m.get("parts", []) for m in user_group]
                merged_parts = cls._merge_parts_sequences(parts_seq)
                merged_msg = {
                    "role": "user",
                    "parts": merged_parts,
                }
                if last_id:
                    merged_msg["_msg_id"] = last_id
                if all_ids:
                    merged_msg["_merged_from"] = all_ids
                merged_messages.append(merged_msg)
            user_group = []

        for msg in prev_or_messages:
            if isinstance(msg, dict) and msg.get("role") == "user":
                user_group.append(msg)
            else:
                flush_user_group()
                merged_messages.append(msg)
        flush_user_group()
        return merged_messages

    @staticmethod
    def _extract_checkpoint_summary_entry(ckpt_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Extrait une entrée normalisée de point de contrôle à partir d'un dict v1 ou v2."""
        return _extract_checkpoint_summary_entry(ckpt_dict)

    @classmethod
    def normalize_checkpoint_payload(cls, raw_or_dict: Any) -> Optional[Dict[str, Any]]:
        """Normalise un payload context_checkpoint v1/v2 en schéma v2."""
        return normalize_checkpoint_payload(raw_or_dict)

    @classmethod
    def prune_checkpoint_payload(
        cls,
        raw_or_dict: Any,
        *,
        cutoff_ts: Optional[int] = None,
        dead_msg_ids: Optional[Set[str]] = None,
        live_msg_ids: Optional[Set[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Élague les entrées de checkpoints selon cutoff_ts, dead_msg_ids et live_msg_ids."""
        return prune_checkpoint_payload(
            raw_or_dict,
            cutoff_ts=cutoff_ts,
            dead_msg_ids=dead_msg_ids,
            live_msg_ids=live_msg_ids,
        )

    @classmethod
    def get_session_checkpoints(cls, user_id: str, chat_id: str) -> List[Dict[str, Any]]:
        """Lit les points de contrôle normalisés d'une session sans créer de DB fantôme."""
        if not user_id or not chat_id:
            return []
        db_path = get_echo_db_path(user_id=user_id, chat_id=chat_id)
        if not db_path or not os.path.isfile(db_path):
            return []

        state_mgr = EchoStateManager(user_id=user_id, chat_id=chat_id)
        raw_ckpt = state_mgr.get_session_setting("context_checkpoint")
        ckpt = cls.normalize_checkpoint_payload(raw_ckpt)
        return list(ckpt.get("checkpoints") or []) if ckpt else []

    @classmethod
    def resolve_active_window(
        cls,
        messages: List[Dict[str, Any]],
        checkpoint: Optional[Dict[str, Any]],
        branch_messages: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Résout la fenêtre active de messages pour EchoOrchestrator.prepare_context().
        Retourne (prefix_contents, cut_msg_idx) et réhydrate les 'id' et 'updated_at'
        depuis branch_messages sur la tranche TAIL afin que get_signature_by_id fonctionne en O(1).
        """
        if not checkpoint or not isinstance(checkpoint, dict):
            return [], 0

        summary_xml = checkpoint.get("summary_xml", "")
        if not summary_xml:
            return [], 0

        pivot_msg_id = checkpoint.get("pivot_msg_id")
        break_ids: Set[str] = set()
        if pivot_msg_id:
            break_ids.add(str(pivot_msg_id))
        if checkpoint.get("head_last_msg_id"):
            break_ids.add(str(checkpoint["head_last_msg_id"]))
        for tid in checkpoint.get("tail_anchor_ids") or []:
            break_ids.add(str(tid))

        # Réhydratation O(1) des IDs et timestamps depuis branch_messages avant recherche d'ID
        if branch_messages:
            cls.rehydrate_messages_metadata(messages, branch_messages)

        p_turns = cls.split_into_turns(messages, break_on_ids=break_ids)
        if not p_turns:
            return [], 0

        pivot_idx = cls.resolve_pivot_turn_index(p_turns, checkpoint)
        cut_msg_idx = p_turns[pivot_idx]["start_msg_idx"] if pivot_idx < len(p_turns) else p_turns[-1]["start_msg_idx"]

        if cut_msg_idx <= 0:
            return [], 0

        prefix_contents = [
            {"role": "user", "parts": [{"text": summary_xml}]},
            {"role": "model", "parts": [{"text": CONTEXT_COMPACTION_ACK_MESSAGE}]},
        ]
        return prefix_contents, cut_msg_idx

    @classmethod
    async def prepare_compaction_context(
        cls,
        user_id: str,
        chat_id: str,
        *,
        trigger_pct: float,
        strict_above: bool = False,
        messages: Optional[List[Dict[str, Any]]] = None,
        state_mgr: Optional[EchoStateManager] = None,
        max_context_tokens: Optional[int] = None,
        overhead_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Prépare le contexte de compaction (vérification seuil, branche active et recalcul après suppressions)."""
        sm = state_mgr or EchoStateManager(user_id=user_id, chat_id=chat_id)
        last_stats = sm.get_last_context_stats()
        ctx_limit = (
            max_context_tokens
            if (isinstance(max_context_tokens, int) and max_context_tokens > 0)
            else cls.resolve_max_context_tokens(user_id, chat_id)
        )
        prompt_tokens = int((last_stats or {}).get("promptTokenCount", 0) or 0)
        explicit_overhead = _extract_explicit_overhead(overhead_tokens, last_stats)

        if explicit_overhead is not None:
            thresholds = compute_context_thresholds(ctx_limit, explicit_overhead)
            usable_budget = thresholds["usable_budget"]
            eff_overhead = explicit_overhead
            trigger_tokens = int(usable_budget * float(trigger_pct))
            conv_tokens = max(0, prompt_tokens - eff_overhead)
            metric_tokens = conv_tokens
            if usable_budget < 4096 and not strict_above:
                return {
                    "eligible": False,
                    "has_stats": bool(last_stats),
                    "reason": "usable_budget_too_small",
                    "current_tokens": prompt_tokens,
                    "conv_tokens": conv_tokens,
                    "trigger_tokens": trigger_tokens,
                    "usable_budget": usable_budget,
                    "overhead_tokens": eff_overhead,
                    "max_context_tokens": ctx_limit,
                    "past_messages": [],
                    "incoming_msg": None,
                }
        else:
            eff_overhead = min(ECHO_BASELINE_OVERHEAD_ESTIMATE, int(ctx_limit * 0.15))
            usable_budget = compute_context_thresholds(ctx_limit, eff_overhead)["usable_budget"]
            trigger_tokens = int(ctx_limit * float(trigger_pct))
            conv_tokens = prompt_tokens
            metric_tokens = prompt_tokens

        def _exceeds(toks: int) -> bool:
            return (toks > trigger_tokens) if strict_above else (toks >= trigger_tokens)

        if not last_stats or not _exceeds(metric_tokens):
            res_skip: Dict[str, Any] = {
                "eligible": False,
                "has_stats": bool(last_stats),
                "current_tokens": prompt_tokens,
                "trigger_tokens": trigger_tokens,
                "max_context_tokens": ctx_limit,
                "past_messages": [],
                "incoming_msg": None,
            }
            if explicit_overhead is not None:
                res_skip["conv_tokens"] = conv_tokens
                res_skip["usable_budget"] = usable_budget
                res_skip["overhead_tokens"] = eff_overhead
            return res_skip

        current_tokens = prompt_tokens
        incoming_msg: Optional[Dict[str, Any]] = messages[-1] if messages else None
        past_messages: List[Dict[str, Any]] = list(messages[:-1]) if messages else []
        try:
            branch = await cls.load_active_branch_messages(chat_id)
            if branch:
                branch_ids = {
                    str(m.get("id"))
                    for m in branch
                    if isinstance(m, dict) and m.get("id")
                }
                past_messages = list(branch)
                trailing_users = []
                while past_messages and cls.is_real_user_turn(past_messages[-1]):
                    trailing_users.insert(0, past_messages.pop())
                if messages is not None and len(trailing_users) > 1:
                    incoming_msg = {
                        "role": "user",
                        "content": "\n\n".join(str(u.get("content") or "") for u in trailing_users),
                    }

                last_turn_id = last_stats.get("last_turn_msg_id")
                if last_turn_id and str(last_turn_id) not in branch_ids:
                    raw_ckpt = sm.get_session_setting("context_checkpoint")
                    ckpt = orjson.loads(raw_ckpt) if raw_ckpt else None
                    turns = cls.split_into_turns(past_messages, state_mgr=sm)
                    p_idx = cls.resolve_pivot_turn_index(turns, ckpt) if ckpt else 0
                    ckpt_toks = int((ckpt or {}).get("checkpoint_tokens", 0)) if p_idx > 0 else 0
                    tail_toks = sum(int(t.get("tokens_est", 0)) for t in turns[p_idx:])
                    inc_toks = estimate_token_size(incoming_msg) if incoming_msg else 0
                    recalc_conv_tokens = ckpt_toks + tail_toks + inc_toks
                    if explicit_overhead is not None:
                        conv_tokens = recalc_conv_tokens
                        current_tokens = recalc_conv_tokens + eff_overhead
                        metric_tokens = conv_tokens
                    else:
                        conv_tokens = recalc_conv_tokens
                        current_tokens = recalc_conv_tokens
                        metric_tokens = current_tokens
                    if not _exceeds(metric_tokens):
                        updated_stats = dict(last_stats)
                        updated_stats["promptTokenCount"] = current_tokens
                        updated_stats["totalTokenCount"] = current_tokens
                        updated_stats["last_turn_msg_id"] = turns[-1]["user_msg_id"] if turns else None
                        sm.save_context_stats(updated_stats)
                        res_recalc: Dict[str, Any] = {
                            "eligible": False,
                            "has_stats": True,
                            "current_tokens": current_tokens,
                            "trigger_tokens": trigger_tokens,
                            "max_context_tokens": ctx_limit,
                            "past_messages": past_messages,
                            "incoming_msg": incoming_msg,
                        }
                        if explicit_overhead is not None:
                            res_recalc["conv_tokens"] = conv_tokens
                            res_recalc["usable_budget"] = usable_budget
                            res_recalc["overhead_tokens"] = eff_overhead
                        return res_recalc
        except Exception:
            pass

        res_ok: Dict[str, Any] = {
            "eligible": True,
            "has_stats": True,
            "current_tokens": current_tokens,
            "trigger_tokens": trigger_tokens,
            "max_context_tokens": ctx_limit,
            "past_messages": past_messages,
            "incoming_msg": incoming_msg,
        }
        if explicit_overhead is not None:
            res_ok["conv_tokens"] = conv_tokens
            res_ok["usable_budget"] = usable_budget
            res_ok["overhead_tokens"] = eff_overhead
        return res_ok

    @staticmethod
    async def _broadcast_compaction_status(
        user_id: str,
        chat_id: str,
        *,
        active: bool,
        stage: str = "",
        model: Optional[str] = None,
        delta_turns: int = 0,
        keep_recent_turns: int = 0,
    ) -> None:
        """Diffuse l'état temps réel de compaction sur EchoWindowManager (mutualisé Auto & Manuel)."""
        if not user_id or not chat_id:
            return
        try:
            from echo_window_manager import get_window_manager

            await get_window_manager().broadcast_to_chat(
                user_id,
                chat_id,
                {
                    "type": "echo_compaction_status",
                    "chat_id": chat_id,
                    "payload": {
                        "chat_id": chat_id,
                        "active": bool(active),
                        "stage": stage,
                        "model": model,
                        "delta_turns": int(delta_turns or 0),
                        "keep_recent_turns": int(keep_recent_turns or 0),
                    },
                },
            )
        except Exception as e:
            logger.debug(f"ECHO Compaction: Broadcast status ignoré ({e})")

    @classmethod
    async def execute_compaction(
        cls,
        user_id: str,
        chat_id: str,
        past_messages: List[Dict[str, Any]],
        incoming_user_msg: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        events: Optional[Any] = None,
        target_context_pct: Optional[float] = None,
        compressed_share_pct: Optional[float] = None,
        kept_share_pct: Optional[float] = None,
        min_turns_required: Optional[int] = None,
        target_model: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Exécute la Compaction Contextuelle In-Place sur les tours passés complets (past_messages) :
        1. Découpe past_messages en tours et calcule le pivot selon la répartition (ex: 63% compressé / 37% gardé de 20%).
        2. Sérialise les tours de HEAD sans aucune troncature et avec leurs AEC.
        3. Résout le modèle le plus haut disponible par clamping et cascade descendante.
        4. Distille via EchoEngineRouter.call (LANE_BACKGROUND) en surchargeant le thinking à "low" pour Prometheus et en préservant le thinking nominal en cascade.
        5. Scelle <artifact id="AEC_context_checkpoint"> dans echo_settings['context_checkpoint'].
        """
        from engines import EchoEngineRouter
        from engines.specs import LANE_BACKGROUND

        eff_lang = lang or echo_i18n.resolve_backend_lang(
            user_id=user_id,
            meta_vars=(metadata or {}).get("variables"),
        )
        state_mgr = EchoStateManager(user_id=user_id, chat_id=chat_id)
        raw_ckpt = state_mgr.get_session_setting("context_checkpoint")
        existing_ckpt = cls.normalize_checkpoint_payload(raw_ckpt)

        break_ids: Set[str] = set()
        if existing_ckpt:
            if existing_ckpt.get("pivot_msg_id"):
                break_ids.add(str(existing_ckpt["pivot_msg_id"]))
            if existing_ckpt.get("head_last_msg_id"):
                break_ids.add(str(existing_ckpt["head_last_msg_id"]))
            for tid in existing_ckpt.get("tail_anchor_ids") or []:
                break_ids.add(str(tid))
            for ck_entry in existing_ckpt.get("checkpoints") or []:
                if ck_entry.get("pivot_msg_id"):
                    break_ids.add(str(ck_entry["pivot_msg_id"]))
                if ck_entry.get("head_last_msg_id"):
                    break_ids.add(str(ck_entry["head_last_msg_id"]))

        turns = cls.split_into_turns(past_messages, state_mgr=state_mgr, break_on_ids=break_ids)
        min_req = (
            min_turns_required
            if min_turns_required is not None
            else COMPACTION_MIN_TURNS_REQUIRED
        )
        if len(turns) < min_req:
            return {
                "ok": False,
                "reason": echo_i18n.t(
                    "echo.lib.core.compaction_too_few_turns",
                    eff_lang,
                    turns_count=len(turns),
                    min_req=min_req,
                ),
            }

        incoming_tokens = (
            estimate_token_size(incoming_user_msg) if incoming_user_msg else 0
        )
        ctx_limit = cls.resolve_max_context_tokens(user_id, chat_id)
        last_stats_for_pivot = state_mgr.get_last_context_stats()
        explicit_pivot_overhead = _extract_explicit_overhead(None, last_stats_for_pivot)
        plan = cls.compute_adaptive_pivot(
            turns=turns,
            existing_checkpoint=existing_ckpt,
            target_context_pct=target_context_pct,
            compressed_share_pct=compressed_share_pct,
            kept_share_pct=kept_share_pct,
            incoming_user_tokens=incoming_tokens,
            lang=eff_lang,
            max_context_tokens=ctx_limit,
            overhead_tokens=explicit_pivot_overhead,
        )
        if not plan.get("eligible"):
            return {
                "ok": False,
                "reason": plan.get(
                    "reason",
                    echo_i18n.t(
                        "echo.lib.core.compaction_not_eligible", eff_lang
                    ),
                ),
            }

        try:
            await cls._broadcast_compaction_status(
                user_id,
                chat_id,
                active=True,
                stage="preparing",
                delta_turns=plan["delta_turns_count"],
                keep_recent_turns=plan["keep_recent_turns"],
            )

            serialized_delta = cls.format_turns_for_distillation(plan["delta_turns"], state_mgr=state_mgr)
            sqlite_snapshot = cls.build_sqlite_resources_snapshot(user_id, chat_id)

            compressed_budget = int(plan["compressed_budget_tokens"])
            api_max_output_tokens = min(compressed_budget, cls.GEMINI_MAX_OUTPUT_TOKENS)

            prompt_parts: List[str] = [
                f"<COMPRESSION_BUDGET>\n"
                f"Budget cible maximal pour ce Checkpoint : {compressed_budget} tokens "
                f"(capacité de sortie maximale : {api_max_output_tokens} tokens).\n"
                f"INJONCTION D'EXHAUSTIVITÉ & EXPLOITATION CAPACITAIRE : Le Modèle DOIT exploiter pleinement la capacité disponible pour fournir une archive technique hautement détaillée et approfondie, restituant l'intégralité du code critique, des données extraites, des raisonnements complets et de la chronologie des échanges.\n"
                f"</COMPRESSION_BUDGET>"
            ]
            if existing_ckpt and existing_ckpt.get("summary_md"):
                prompt_parts.append(
                    f"<PREVIOUS_CHECKPOINT compacted_turns=\"{existing_ckpt.get('pivot_turn_idx', 0)}\">\n"
                    f"{existing_ckpt['summary_md']}\n"
                    f"</PREVIOUS_CHECKPOINT>"
                )
            prompt_parts.append(
                f"<NEW_CONVERSATION_TURNS from_turn=\"{plan['old_pivot_turn_idx'] + 1}\" to_turn=\"{plan['new_pivot_turn_idx']}\">\n"
                f"{serialized_delta}\n"
                f"</NEW_CONVERSATION_TURNS>"
            )
            if sqlite_snapshot:
                prompt_parts.append(
                    f"<ACTIVE_SQLITE_RESOURCES>\n{sqlite_snapshot}\n</ACTIVE_SQLITE_RESOURCES>"
                )

            user_prompt = "\n\n".join(prompt_parts)

            # Résolution du modèle le plus haut disponible par clamping
            start_model = target_model or clamp_model("MODEL_PROMETHEUS", metadata, user_id=user_id)
            if start_model not in ECHO_MODELS_REGISTRY:
                start_model = "MODEL_APOLLO"
            candidate_models = get_descending_cascade(start_model, include_start=True)
            if not candidate_models:
                candidate_models = [start_model]

            summary_md = ""
            model_used = None
            router = EchoEngineRouter()
            distill_payload = {
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "systemInstruction": {"parts": [{"text": SYS_COMPACTION_DISTILL}]},
            }
            for cand_model in candidate_models:
                await cls._broadcast_compaction_status(
                    user_id,
                    chat_id,
                    active=True,
                    stage="distilling",
                    model=cand_model,
                    delta_turns=plan["delta_turns_count"],
                    keep_recent_turns=plan["keep_recent_turns"],
                )
                try:
                    thinking_override = ECHO_THINKING_LIGHT_TASK if cand_model in ("MODEL_PROMETHEUS", "MODEL_ATHENA") else None
                    _, m_spec, _ = router.resolve_binding(user_id, cand_model, chat_id=chat_id)
                    eff_max_out = (
                        min(api_max_output_tokens, m_spec.max_output_tokens)
                        if m_spec.max_output_tokens
                        else api_max_output_tokens
                    )
                    cand_payload = distill_payload
                    if eff_max_out != api_max_output_tokens:
                        src_text = distill_payload["contents"][0]["parts"][0]["text"]
                        patched_text = src_text.replace(
                            f"(capacité de sortie maximale : {api_max_output_tokens} tokens)",
                            f"(capacité de sortie maximale : {eff_max_out} tokens)",
                            1,
                        )
                        cand_payload = {
                            **distill_payload,
                            "contents": [{"role": "user", "parts": [{"text": patched_text}]}],
                        }
                    raw_resp = await router.call(
                        user_id,
                        cand_model,
                        cand_payload,
                        chat_id=chat_id,
                        lane=LANE_BACKGROUND,
                        timeout=240,
                        requested_thinking=thinking_override,
                        requested_max_output=eff_max_out,
                        include_thoughts=False,
                    )
                    if isinstance(raw_resp, str):
                        res = raw_resp
                    elif isinstance(raw_resp, dict):
                        cands = raw_resp.get("candidates") or []
                        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                        res = "".join(
                            str(p.get("text") or "")
                            for p in parts
                            if isinstance(p, dict) and not p.get("thought")
                        )
                    else:
                        res = ""
                    if res and str(res).strip():
                        summary_md = str(res).strip()
                        model_used = cand_model
                        break
                    logger.warning(f"ECHO Compaction: Distillation vide avec {cand_model}, tentative suivante...")
                except Exception as e:
                    logger.warning(f"ECHO Compaction: Échec {cand_model} ({e}), repli cascade...")

            if not summary_md or not summary_md.strip():
                return {
                    "ok": False,
                    "reason": echo_i18n.t(
                        "echo.lib.core.compaction_empty_distillation", eff_lang
                    ),
                }

            await cls._broadcast_compaction_status(
                user_id,
                chat_id,
                active=True,
                stage="sealing",
                model=model_used,
                delta_turns=plan["delta_turns_count"],
                keep_recent_turns=plan["keep_recent_turns"],
            )

            compaction_count = int((existing_ckpt or {}).get("compaction_count", 0)) + 1
            try:
                now_dt = datetime.now(ZoneInfo("Europe/Paris"))
            except Exception:
                now_dt = datetime.now()
            now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
            summary_xml = EchoAEC.render_context_checkpoint(
                summary_md=summary_md,
                resources_snapshot=sqlite_snapshot,
                compacted_turns=plan["new_pivot_turn_idx"],
                compaction_count=compaction_count,
                timestamp_str=now_str,
            )

            created_at = int(time.time())
            checkpoint_tokens = estimate_token_size(summary_xml)
            ckpt_entry = cls._extract_checkpoint_summary_entry(
                {
                    "compaction_count": compaction_count,
                    "pivot_turn_idx": plan["new_pivot_turn_idx"],
                    "pivot_msg_id": plan["pivot_msg_id"],
                    "head_last_msg_id": plan.get("head_last_msg_id"),
                    "tail_anchor_ids": plan.get("tail_anchor_ids", []),
                    "keep_recent_turns": plan["keep_recent_turns"],
                    "checkpoint_tokens": checkpoint_tokens,
                    "created_at": created_at,
                }
            )

            prev_checkpoints = list((existing_ckpt or {}).get("checkpoints") or [])
            new_pivot_id = ckpt_entry.get("pivot_msg_id")
            dedup_checkpoints = [
                c
                for c in prev_checkpoints
                if not (
                    (c.get("pivot_msg_id"), c.get("compaction_count"))
                    == (new_pivot_id, compaction_count)
                    or (new_pivot_id and c.get("pivot_msg_id") == new_pivot_id)
                )
            ]
            dedup_checkpoints.append(ckpt_entry)
            checkpoints_list = dedup_checkpoints[-ECHO_COMPACTION_MAX_CHECKPOINTS:]

            new_ckpt = {
                "version": ECHO_COMPACTION_CHECKPOINT_VERSION,
                "compaction_count": compaction_count,
                "pivot_turn_idx": plan["new_pivot_turn_idx"],
                "pivot_msg_id": plan["pivot_msg_id"],
                "head_last_msg_id": plan.get("head_last_msg_id"),
                "keep_recent_turns": plan["keep_recent_turns"],
                "tail_anchor_ids": plan.get("tail_anchor_ids", []),
                "summary_md": summary_md.strip(),
                "summary_xml": summary_xml,
                "checkpoint_tokens": checkpoint_tokens,
                "tail_tokens_est": plan["tail_tokens_est"],
                "created_at": created_at,
                "checkpoints": checkpoints_list,
            }
            state_mgr.save_session_setting(
                "context_checkpoint", orjson.dumps(new_ckpt).decode("utf-8")
            )
            try:
                cls._prune_inactive_tool_packs_after_compaction(
                    turns[plan["new_pivot_turn_idx"]:], state_mgr, chat_id
                )
            except Exception as e:
                logger.debug(
                    f"ECHO Compaction: Purge tool packs ignorée ({e})"
                )

            try:
                from echo_window_manager import get_window_manager

                await get_window_manager().broadcast_to_chat(
                    user_id,
                    chat_id,
                    {
                        "type": "echo_context_checkpoint",
                        "chat_id": chat_id,
                        "payload": {
                            "chat_id": chat_id,
                            "compaction_count": compaction_count,
                            "checkpoints": checkpoints_list,
                        },
                    },
                )
            except Exception as e:
                logger.debug(f"ECHO Compaction: Broadcast window manager ignoré ({e})")

            # Enregistre les métriques de compaction dans context_stats
            new_est_prompt = (
                new_ckpt["checkpoint_tokens"] + plan["tail_tokens_est"] + incoming_tokens
            )
            state_mgr.archive_previous_context_stats()
            state_mgr.save_context_stats(
                {
                    "promptTokenCount": new_est_prompt,
                    "totalTokenCount": new_est_prompt,
                    "cachedContentTokenCount": 0,
                    "candidatesTokenCount": 0,
                    "compaction_count": compaction_count,
                    "compacted_turns": plan["new_pivot_turn_idx"],
                }
            )

            try:
                from echo_window_manager import get_window_manager

                wm = get_window_manager()
                snap = wm.get_chat_snapshot(user_id, chat_id)
                payload = dict(snap.get("context_stats") or {}) if isinstance(snap, dict) else {}
                payload.setdefault("chat_id", chat_id)
                await wm.send_to_user(
                    user_id,
                    {
                        "type": "echo_context_gauge",
                        "chat_id": chat_id,
                        "payload": payload,
                    },
                )
            except Exception as e:
                logger.debug(f"ECHO Compaction: Broadcast context gauge ignoré ({e})")

            EchoAEC.record_event(
                state_manager=state_mgr,
                event_name="context_compaction",
                status="completed",
                summary=(
                    f"Compaction contextuelle #{compaction_count} exécutée via {model_used or 'LLM'} : "
                    f"tours 1 à {plan['new_pivot_turn_idx']} consolidés dans <artifact id=\"AEC_context_checkpoint\">, "
                    f"{plan['keep_recent_turns']} tour(s) récent(s) maintenu(s) intact(s)."
                ),
                resource_type="aec_event",
            )

            return {
                "ok": True,
                "compaction_count": compaction_count,
                "compacted_turns": plan["new_pivot_turn_idx"],
                "model_used": model_used,
                "delta_turns_count": plan["delta_turns_count"],
                "keep_recent_turns": plan["keep_recent_turns"],
                "checkpoint_tokens": checkpoint_tokens,
                "tail_tokens_est": plan["tail_tokens_est"],
                "checkpoints": checkpoints_list,
            }
        finally:
            await cls._broadcast_compaction_status(
                user_id,
                chat_id,
                active=False,
                stage="done",
            )

    @staticmethod
    def _parse_tool_args_dict(raw_args: Any) -> Dict[str, Any]:
        """Parse les arguments d'appel d'outil en dictionnaire."""
        if isinstance(raw_args, dict):
            return raw_args
        if isinstance(raw_args, str):
            text = raw_args.strip()
            if not text:
                return {}
            try:
                parsed = orjson.loads(text)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    @classmethod
    def _extract_tail_tool_packs(
        cls,
        turns_tail: List[Dict],
        state_mgr: Any,
        tool_to_pack: Dict[str, str],
    ) -> Set[str]:
        """Collecte les packs référencés dans la queue conservée."""
        kept: Set[str] = set()
        for t in turns_tail:
            for m in t.get("messages", []):
                if m.get("role") == "user":
                    continue
                calls: List[Tuple[str, Dict[str, Any]]] = []
                mid = str(m.get("_echo_turn_asst_id") or m.get("id") or "")
                shadow = (
                    state_mgr.get_shadow(mid)
                    if mid and state_mgr
                    else None
                )
                if shadow:
                    entries = (
                        shadow
                        if isinstance(shadow, list)
                        else ([shadow] if isinstance(shadow, dict) else [])
                    )
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        direct_fc = entry.get("functionCall")
                        if isinstance(direct_fc, dict) and direct_fc.get(
                            "name"
                        ):
                            calls.append(
                                (
                                    str(direct_fc["name"]),
                                    cls._parse_tool_args_dict(
                                        direct_fc.get("args")
                                    ),
                                )
                            )
                        parts = entry.get("parts")
                        if isinstance(parts, list):
                            for p in parts:
                                if not isinstance(p, dict):
                                    continue
                                fc = p.get("functionCall")
                                if isinstance(fc, dict) and fc.get("name"):
                                    calls.append(
                                        (
                                            str(fc["name"]),
                                            cls._parse_tool_args_dict(
                                                fc.get("args")
                                            ),
                                        )
                                    )
                if not calls:
                    tool_calls = m.get("tool_calls")
                    if isinstance(tool_calls, list):
                        for tc in tool_calls:
                            if not isinstance(tc, dict):
                                continue
                            fn_obj = (
                                tc.get("function")
                                if isinstance(tc.get("function"), dict)
                                else {}
                            )
                            fn_name = fn_obj.get("name") or tc.get("name")
                            if fn_name:
                                raw_args = (
                                    fn_obj.get("arguments")
                                    if "arguments" in fn_obj
                                    else tc.get("arguments")
                                )
                                calls.append(
                                    (
                                        str(fn_name),
                                        cls._parse_tool_args_dict(raw_args),
                                    )
                                )
                    output_items = m.get("output")
                    if isinstance(output_items, list):
                        for out_item in output_items:
                            if (
                                isinstance(out_item, dict)
                                and out_item.get("type") == "function_call"
                                and out_item.get("name")
                            ):
                                calls.append(
                                    (
                                        str(out_item["name"]),
                                        cls._parse_tool_args_dict(
                                            out_item.get("arguments")
                                        ),
                                    )
                                )
                for fn_name, args_dict in calls:
                    if fn_name in tool_to_pack:
                        kept.add(tool_to_pack[fn_name])
                    if (
                        fn_name == ECHO_ACTIVATE_TOOL_PACKS_NAME
                        and isinstance(args_dict, dict)
                    ):
                        for pid in args_dict.get("pack_ids") or []:
                            if isinstance(pid, str) and pid in ECHO_TOOL_PACKS:
                                kept.add(pid)
        return kept

    @classmethod
    def _prune_inactive_tool_packs_after_compaction(
        cls,
        turns_tail: List[Dict],
        state_mgr: Any,
        chat_id: str,
        tool_to_pack: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        """Élague les packs actifs absents de la queue post-compaction."""
        active_packs = parse_active_tool_packs(
            state_mgr.get_session_setting(ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY)
        )
        if not active_packs:
            return []
        resolved_map = tool_to_pack
        if resolved_map is None:
            try:
                from echo_subagent_hub import get_chat_tools

                resolved_map = inspect_tools_pack_registry(
                    get_chat_tools(chat_id)
                )["tool_to_pack"]
            except Exception as e:
                logger.debug(
                    f"ECHO Compaction: Résolution tool_to_pack ignorée ({e})"
                )
                resolved_map = {}
        if not resolved_map:
            return active_packs
        kept = cls._extract_tail_tool_packs(
            turns_tail, state_mgr, resolved_map
        )
        new_active = [p for p in active_packs if p in kept]
        if new_active != active_packs:
            state_mgr.save_session_setting(
                ECHO_ACTIVE_TOOL_PACKS_SETTING_KEY,
                orjson.dumps(new_active).decode("utf-8"),
            )
        return new_active
