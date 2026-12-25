# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Channels Foundation
author: Wilfried BARNAVON
version: 6.65.3.1
description: Socle SSOT pur des Canaux ECHO Multi-Utilisateurs (constantes, ContextVar, filtrage/garde MPSI, suture silencieuse, digest partenaire et signaux).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.3.1: Plafond ECHO_CHANNEL_DIGEST_MAX_TOKENS (4096) sur load_channel_public_digest_for_partner, ajout invalidate_channel_session_cache et correction cardinalités.
# 6.49.4.1: Mise à jour des listes blanches canaux (consult_multimedia_file, manage_skills) et garde MPSI lecture sur echo_partner.
# 6.47.4.1: Renommage de search_maps en search_show_maps dans ECHO0_ALLOWED_TOOLS et PARTNER_ALLOWED_TOOLS.
# 6.30.2.2: Bascule Écho #0 en liste blanche stricte ECHO0_ALLOWED_TOOLS (33 outils) avec blocage filtrage tag sur search_sessions_context, et alignement PARTNER_ALLOWED_TOOLS (11 outils lecture seule).
# 6.30.2.1: Ré-export SSOT ECHO_CHANNEL_THINKING_LEVEL et ECHO_CHANNEL_MAX_OUTPUT_TOKENS depuis echo_constants et suppression des bornes CHANNEL_MIN/MAX_OUTPUT_TOKENS.

import contextvars
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from echo_constants import (
    CHARS_PER_TOKEN,
    ECHO_CHANNEL_DIGEST_MAX_TOKENS,
    ECHO_CHANNEL_MAX_OUTPUT_TOKENS,
    ECHO_CHANNEL_THINKING_LEVEL,
)

logger = logging.getLogger("echo.channels")

# ==============================================================================
# Constantes SSOT Canaux ECHO (Contrats C1, C2, C5)
# ==============================================================================
CHANNEL_DEFAULT_THINKING_LEVEL = ECHO_CHANNEL_THINKING_LEVEL
CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS = ECHO_CHANNEL_MAX_OUTPUT_TOKENS
CHANNEL_MAX_MEMBERS = 8
CHANNEL_DEBOUNCE_SEC = 4.5
CHANNEL_MAX_DEBOUNCE_WAIT_SEC = 20.0

ECHO0_ALLOWED_TOOLS = frozenset({
    # RAG session local (3)
    "search_sessions_context",
    "save_session_context",
    "delete_session_context_source",
    # Web & Cartes (4)
    "search_web",
    "search_instant_answer",
    "analyze_web_page",
    "search_show_maps",
    # Fichiers & Registre (6)
    "query_registry",
    "read_raw_file_content",
    "consult_multimedia_file",
    "show_image_to_user",
    "get_file_metadata",
    "calculate_file_hashes",
    # Codex local (12)
    "create_codex",
    "edit_codex",
    "delete_codex",
    "read_codex",
    "restore_codex",
    "search_codex",
    "summarize_codex",
    "list_codex",
    "history_codex",
    "open_codex_ui",
    "create_codex_directory",
    "move_codex",
    # Visuels (3)
    "generate_rich_visualization",
    "generate_image",
    "close_image_session",
    # Utilitaires neutres (5)
    "tool_advisor",
    "activate_tool_packs",
    "read_tool_output",
    "delete_tool_output",
    "get_context_load",
})

PARTNER_ALLOWED_TOOLS = frozenset({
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
})

# ==============================================================================
# ContextVar & Cache LRU de Résolution (sans dépendance FastAPI ni webui.db)
# ==============================================================================
ECHO_CHANNEL_CONTEXT: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "ECHO_CHANNEL_CONTEXT", default=None
)

_CHANNEL_CTX_CACHE_MAX = 256
_CHANNEL_SESSION_CTX_CACHE: "OrderedDict[Tuple[str, str], Tuple[Any, Optional[dict]]]" = OrderedDict()
_CHANNEL_CTX_CACHE_LOCK = threading.Lock()

_GENDER_LABEL_MAP = {
    "M": "Homme",
    "H": "Homme",
    "MALE": "Homme",
    "HOMME": "Homme",
    "F": "Femme",
    "FEMALE": "Femme",
    "FEMME": "Femme",
    "X": "Neutre",
    "NEUTRE": "Neutre",
}

_MENTION_TAG_RE = re.compile(r"<@([A-Za-z]+):([^|>]+?)(?:\|([^>]+?))?>")
_ECHO0_PLAIN_MENTION_RE = re.compile(
    r"(?:^|[\s(\[{\"\'])@(?:[eé]cho)(?:\s*#?\s*0)?(?=$|[\s.,!?;:)\]}\"\'])",
    re.IGNORECASE,
)
_ANY_PLAIN_MENTION_RE = re.compile(
    r"(?:^|[\s(\[{\"\'])@([^\s.,!?;:)\]}\"\'<>]+)",
    re.IGNORECASE,
)
_SLASH_COMMAND_RE = re.compile(r"^\s*/[a-zA-Z0-9_-]+")
_USER_TAG_EXTRACT_RE = re.compile(
    r"<REQUETE_UTILISATEUR>\s*(.*?)\s*</REQUETE_UTILISATEUR>",
    re.DOTALL,
)
_TRIVIAL_ACKS = frozenset({
    "ok",
    "okay",
    "oui",
    "non",
    "merci",
    "top",
    "super",
    "cool",
    "parfait",
    "d'accord",
    "d accord",
    "dac",
    "vu",
    "ca marche",
    "ça marche",
    "noted",
    "yes",
    "no",
    "thanks",
    "thx",
    "👍",
    "👌",
    "✅",
})


def _cache_get(key: Tuple[str, str]) -> Optional[Tuple[Any, Optional[dict]]]:
    with _CHANNEL_CTX_CACHE_LOCK:
        entry = _CHANNEL_SESSION_CTX_CACHE.get(key)
        if entry is not None:
            _CHANNEL_SESSION_CTX_CACHE.move_to_end(key)
        return entry


def _cache_set(key: Tuple[str, str], stamp: Any, ctx: Optional[dict]) -> None:
    stored = dict(ctx) if isinstance(ctx, dict) else None
    with _CHANNEL_CTX_CACHE_LOCK:
        _CHANNEL_SESSION_CTX_CACHE[key] = (stamp, stored)
        _CHANNEL_SESSION_CTX_CACHE.move_to_end(key)
        while len(_CHANNEL_SESSION_CTX_CACHE) > _CHANNEL_CTX_CACHE_MAX:
            _CHANNEL_SESSION_CTX_CACHE.popitem(last=False)


def invalidate_channel_session_cache(chat_id: str) -> None:
    """Invalide toutes les entrées du cache LRU associées à un identifiant de canal ou chat partenaire."""
    target = str(chat_id or "").strip()
    if not target:
        return
    with _CHANNEL_CTX_CACHE_LOCK:
        stale_keys = [k for k in _CHANNEL_SESSION_CTX_CACHE if k[1] == target]
        for k in stale_keys:
            _CHANNEL_SESSION_CTX_CACHE.pop(k, None)


def _get_db_stamp(db_path: str) -> Tuple[int, int, int]:
    """Empreinte légère (db_mtime_ns, wal_mtime_ns, wal_size) pour invalider le cache LRU sur écriture WAL."""
    db_stat = os.stat(db_path)
    wal_path = f"{db_path}-wal"
    if os.path.exists(wal_path):
        wal_stat = os.stat(wal_path)
        return (db_stat.st_mtime_ns, wal_stat.st_mtime_ns, wal_stat.st_size)
    return (db_stat.st_mtime_ns, 0, 0)


def _context_matches_target(ctx: dict, uid: Optional[str], cid: Optional[str]) -> bool:
    if not uid and not cid:
        return True
    role = ctx.get("role")
    if role == "echo_0":
        cid_ok = (not cid) or (cid == ctx.get("channel_id"))
        uid_ok = (not uid) or (uid in (ctx.get("owner_uid"), ctx.get("master_uid")))
        return cid_ok and uid_ok
    if role == "echo_partner":
        uid_ok = (not uid) or (uid == ctx.get("owner_uid"))
        partner_cid = ctx.get("partner_chat_id")
        cid_ok = (not cid) or (not partner_cid) or (cid == partner_cid)
        return uid_ok and cid_ok
    return True


def resolve_active_channel_context(
    uid: Optional[str],
    cid: Optional[str],
    metadata: Optional[dict],
) -> Optional[dict]:
    """
    Résout le contexte canal actif (`echo_0` ou `echo_partner`) :
    1. `__metadata__["_echo_channel_ctx"]` si présent ;
    2. `ECHO_CHANNEL_CONTEXT.get()` si déjà posé et compatible ;
    3. `echo_settings['channel_ctx_json']` dans `session.db` (lecture readonly + cache LRU).
    """
    if isinstance(metadata, dict) and "_echo_channel_ctx" in metadata:
        meta_ctx = metadata.get("_echo_channel_ctx")
        if isinstance(meta_ctx, dict) and meta_ctx:
            if uid and cid:
                _cache_set((uid, cid), "metadata", meta_ctx)
            return dict(meta_ctx)
        return None

    active = ECHO_CHANNEL_CONTEXT.get()
    if isinstance(active, dict) and active and _context_matches_target(active, uid, cid):
        return dict(active)

    if not uid or not cid:
        return None

    try:
        from echo_paths import get_echo_session_db_path
        from echo_state_manager import open_db

        db_path = get_echo_session_db_path(uid, cid)
    except Exception as exc:
        logger.debug(f"[resolve_active_channel_context] Imports indisponibles: {exc}")
        return None

    if not os.path.exists(db_path):
        cached = _cache_get((uid, cid))
        if cached and cached[0] == "metadata" and isinstance(cached[1], dict):
            return dict(cached[1])
        return None

    try:
        stamp = _get_db_stamp(db_path)
    except OSError:
        return None

    cached = _cache_get((uid, cid))
    if cached is not None and cached[0] == stamp:
        return dict(cached[1]) if isinstance(cached[1], dict) else None

    conn = None
    try:
        conn = open_db(db_path, readonly=True, create=False)
        row = conn.execute(
            "SELECT value FROM echo_settings WHERE key = ?",
            ("channel_ctx_json",),
        ).fetchone()
        raw_val = row[0] if row else None
        parsed = json.loads(raw_val) if raw_val else None
        ctx = parsed if isinstance(parsed, dict) and parsed else None
        _cache_set((uid, cid), stamp, ctx)
        return dict(ctx) if ctx else None
    except Exception as exc:
        logger.debug(f"[resolve_active_channel_context] Lecture session.db ignorée ({uid}/{cid}): {exc}")
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# ==============================================================================
# Filtrage Amont & Garde MPSI KISS
# ==============================================================================
def _extract_tool_name(tool_entry: Any) -> Optional[str]:
    if isinstance(tool_entry, dict):
        fn = tool_entry.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            return str(fn["name"])
        if tool_entry.get("name"):
            return str(tool_entry["name"])
        spec = tool_entry.get("spec")
        if isinstance(spec, dict) and spec.get("name"):
            return str(spec["name"])
    elif isinstance(tool_entry, str):
        return tool_entry
    elif hasattr(tool_entry, "name"):
        val = getattr(tool_entry, "name", None)
        return str(val) if val else None
    return None


def _is_tool_allowed_for_role(tool_name: Optional[str], role: str) -> bool:
    if not tool_name:
        return True
    if role == "echo_0":
        return tool_name in ECHO0_ALLOWED_TOOLS
    if role == "echo_partner":
        return tool_name in PARTNER_ALLOWED_TOOLS
    return True


def filter_tools_for_channel(
    tools: Optional[Any],
    channel_ctx: Optional[dict],
) -> Optional[Any]:
    """
    Filtre les spécifications OpenAPI (`list[dict]`) ou le registre `__tools__` (`dict`)
    selon le rôle canal actif (`echo_0` vs `echo_partner`).
    """
    if not tools or not isinstance(channel_ctx, dict):
        return tools

    role = channel_ctx.get("role")
    if role not in ("echo_0", "echo_partner"):
        return tools

    if isinstance(tools, dict):
        return {
            key: entry
            for key, entry in tools.items()
            if _is_tool_allowed_for_role(_extract_tool_name(entry) or str(key), role)
        }

    if isinstance(tools, (list, tuple)):
        return [
            entry
            for entry in tools
            if _is_tool_allowed_for_role(_extract_tool_name(entry), role)
        ]

    return tools


def get_channel_block_reason(
    tool_name: str,
    call_kwargs: Optional[dict],
    channel_ctx: Optional[dict],
) -> Optional[str]:
    """
    Garde MPSI synchrone/asynchrone exécutée dans `@echo_tool`.
    Retourne un motif de blocage si l'appel viole l'isolation du canal, sinon `None`.
    """
    if not isinstance(channel_ctx, dict) or not channel_ctx:
        return None

    role = channel_ctx.get("role")
    kwargs = call_kwargs if isinstance(call_kwargs, dict) else {}

    if role == "echo_0":
        if tool_name not in ECHO0_ALLOWED_TOOLS:
            return f"[Canal ECHO #0] Outil '{tool_name}' non autorisé en contexte canal (liste blanche stricte MPSI)."
        target_chat_id = kwargs.get("target_chat_id")
        channel_id = str(channel_ctx.get("channel_id") or "")
        if target_chat_id is not None and str(target_chat_id).strip() and str(target_chat_id).strip() != channel_id:
            return (
                f"[Canal ECHO #0] Accès inter-conversation refusé "
                f"(target_chat_id='{target_chat_id}' != channel_id='{channel_id}')."
            )
        if bool(kwargs.get("global_search")):
            return "[Canal ECHO #0] Recherche globale (global_search=True) interdite en contexte canal."
        if tool_name == "search_sessions_context" and kwargs.get("tag") and str(kwargs.get("tag")).strip():
            return "[Canal ECHO #0] Filtrage inter-sessions par tag interdit en contexte canal."

    elif role == "echo_partner":
        if tool_name not in PARTNER_ALLOWED_TOOLS:
            echo_num = channel_ctx.get("echo_number", "?")
            return (
                f"[Partenaire Écho #{echo_num}] Outil '{tool_name}' non autorisé "
                f"en mode Partenaire (liste blanche stricte)."
            )
        if tool_name == "manage_skills":
            skill_action = str(kwargs.get("action") or "").strip().lower()
            if skill_action not in ("list", "read", "search"):
                echo_num = channel_ctx.get("echo_number", "?")
                return (
                    f"[Partenaire Écho #{echo_num}] Action '{skill_action}' de 'manage_skills' "
                    f"non autorisée en mode Partenaire (lecture/recherche uniquement)."
                )

    return None


# ==============================================================================
# Suture Silencieuse, Digest Partenaire & Signaux/Mentions
# ==============================================================================
def _normalize_gender_label(gender: Optional[str]) -> str:
    if not gender:
        return "Neutre"
    key = str(gender).strip().upper()
    return _GENDER_LABEL_MAP.get(key, str(gender).strip() or "Neutre")


def format_channel_speaker_block(
    name: str,
    gender: Optional[str],
    role_label: str,
    text: str,
    is_partner_echo: bool = False,
    echo_number: int = 0,
) -> str:
    """
    Encapsule un message humain ou une publication d'Écho #k dans `<REQUETE_UTILISATEUR>`
    sans attribut XML afin de préserver les regex de fusion consécutive.
    """
    safe_name = (name or "Utilisateur").strip() or "Utilisateur"
    safe_text = (text or "").strip()
    if is_partner_echo:
        header = f"[Intervention publique — Écho #{int(echo_number)} (Partenaire de {safe_name})]"
    else:
        genre_fr = _normalize_gender_label(gender)
        safe_role = (role_label or "Membre").strip() or "Membre"
        header = f"[Locuteur : {safe_name} | Genre : {genre_fr} | Rôle : {safe_role}]"
    return f"<REQUETE_UTILISATEUR>\n{header}\n{safe_text}\n</REQUETE_UTILISATEUR>"


def seal_silent_channel_message(
    master_uid: str,
    channel_id: str,
    message_id: str,
    text: str,
    speaker_name: str = "Utilisateur",
    speaker_gender: Optional[str] = "X",
    role_label: str = "Membre",
    parent_id: Optional[str] = None,
    updated_at: Optional[int] = None,
    is_partner_echo: bool = False,
    echo_number: int = 0,
    channel_ctx: Optional[dict] = None,
    parts_extra: Optional[List[dict]] = None,
) -> Dict[str, Any]:
    """
    Scelle silencieusement un message humain ou une intervention validée d'Écho #k
    dans `session.db` (`message_shadows`) sous `role='user'`, sans appeler le LLM.
    """
    from echo_state_manager import EchoStateManager

    formatted_text = format_channel_speaker_block(
        name=speaker_name,
        gender=speaker_gender,
        role_label=role_label,
        text=text,
        is_partner_echo=is_partner_echo,
        echo_number=echo_number,
    )
    parts: List[Dict[str, Any]] = [{"text": formatted_text}]
    if isinstance(parts_extra, list):
        for extra in parts_extra:
            if isinstance(extra, dict):
                parts.append(extra)

    ts = int(updated_at) if updated_at is not None else int(time.time())
    state = EchoStateManager(user_id=master_uid, chat_id=channel_id)
    state.save_message_shadow(
        message_id=message_id,
        chat_id=channel_id,
        role="user",
        parts=parts,
        updated_at=ts,
        model_id=None,
        parent_id=parent_id,
    )
    if isinstance(channel_ctx, dict) and channel_ctx:
        state.save_session_setting("channel_ctx_json", json.dumps(channel_ctx, ensure_ascii=False))

    return {
        "status": "ok",
        "message_id": message_id,
        "channel_id": channel_id,
        "role": "user",
        "updated_at": ts,
        "parts": parts,
    }


def _extract_public_text_from_parts(parts_json: Optional[str], role: str) -> str:
    if not parts_json:
        return ""
    try:
        parts = json.loads(parts_json)
    except Exception:
        return ""
    if not isinstance(parts, list):
        return ""

    chunks: List[str] = []

    def _collect(items: List[Any], depth: int = 0) -> None:
        if depth > 4:
            return
        for part in items:
            if not isinstance(part, dict):
                continue
            if part.get("thought"):
                continue
            txt = part.get("text")
            if isinstance(txt, str) and txt.strip():
                chunks.append(txt.strip())
            nested = part.get("parts")
            if isinstance(nested, list):
                _collect(nested, depth + 1)

    _collect(parts)

    joined = "\n".join(chunks).strip()
    if not joined:
        return ""
    if role == "user":
        match = _USER_TAG_EXTRACT_RE.search(joined)
        if match:
            return match.group(1).strip()
    return joined


def load_channel_public_digest_for_partner(
    master_uid: str,
    channel_id: str,
    max_messages: int = 30,
    max_tokens: int = ECHO_CHANNEL_DIGEST_MAX_TOKENS,
) -> str:
    """
    Lit en lecture seule (`readonly=True`) les derniers échanges publics du canal
    depuis `/users/{master_uid}/chats/{channel_id}/session.db` pour alimenter une Partenaire Écho #k.
    """
    if not master_uid or not channel_id:
        return ""

    try:
        from echo_paths import get_echo_session_db_path
        from echo_state_manager import open_db

        db_path = get_echo_session_db_path(master_uid, channel_id)
    except Exception as exc:
        logger.debug(f"[load_channel_public_digest_for_partner] Imports indisponibles: {exc}")
        return ""

    if not os.path.exists(db_path):
        return ""

    limit = max(1, int(max_messages or 30))
    max_total_chars = max(256, int(max(1, int(max_tokens or ECHO_CHANNEL_DIGEST_MAX_TOKENS)) * CHARS_PER_TOKEN))
    conn = None
    try:
        conn = open_db(db_path, readonly=True, create=False)
        rows = conn.execute(
            """
            SELECT role, full_parts_json
            FROM message_shadows
            ORDER BY updated_at DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    except Exception as exc:
        logger.debug(f"[load_channel_public_digest_for_partner] Lecture ignorée ({master_uid}/{channel_id}): {exc}")
        return ""
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    if not rows:
        return ""

    recent_first: List[str] = []
    used_chars = 0
    for role, full_parts_json in rows:
        role_str = str(role or "user")
        public_text = _extract_public_text_from_parts(full_parts_json, role_str)
        if not public_text:
            continue
        if len(public_text) > 4000:
            public_text = public_text[:3997] + "..."
        formatted = f"[Écho #0]: {public_text}" if role_str in ("model", "assistant") else public_text
        sep_cost = 2 if recent_first else 0
        if used_chars + sep_cost + len(formatted) > max_total_chars:
            if not recent_first:
                # Le tout dernier message seul dépasse le budget : le tronquer pour conserver le contexte immédiat.
                recent_first.append(formatted[: max_total_chars - 3] + "...")
            break
        recent_first.append(formatted)
        used_chars += sep_cost + len(formatted)

    return "\n\n".join(reversed(recent_first))


def _fallback_extract_mentions(text: str) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    for match in _MENTION_TAG_RE.finditer(text or ""):
        results.append({
            "id_type": match.group(1),
            "id": match.group(2),
            "label": (match.group(3) or "").strip(),
        })
    return results


def _fallback_replace_mentions(text: str) -> str:
    def _repl(match: re.Match) -> str:
        label = (match.group(3) or match.group(2) or "").strip()
        return f"@{label}" if label else ""

    return _MENTION_TAG_RE.sub(_repl, text or "")


def _normalize_extracted_mentions(raw_mentions: Any, fallback_text: str) -> List[Dict[str, str]]:
    normalized: List[Dict[str, str]] = []
    seen = set()

    if isinstance(raw_mentions, list):
        for item in raw_mentions:
            if isinstance(item, dict):
                id_type = str(item.get("id_type") or "")
                target_id = str(item.get("id") or "")
                label = str(item.get("label") or "")
                key = (id_type, target_id)
                if target_id and key not in seen:
                    seen.add(key)
                    normalized.append({"id_type": id_type, "id": target_id, "label": label})
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                key = (str(item[0]), str(item[1]))
                if item[1] and key not in seen:
                    seen.add(key)
                    normalized.append({"id_type": str(item[0]), "id": str(item[1]), "label": ""})

    for fb in _fallback_extract_mentions(fallback_text):
        key = (fb["id_type"], fb["id"])
        if key not in seen:
            seen.add(key)
            normalized.append(fb)

    return normalized


def parse_channel_message_signals(
    content: str,
    reply_to_meta: Optional[dict] = None,
) -> Dict[str, Any]:
    """
    Analyse déterministe 0-token d'un message de canal :
    - extraction/remplacement de mentions OWUI (`open_webui.utils.channels` + repli stdlib) ;
    - détection directe `@Écho`, `@Echo`, `@Écho#0`, `<@M:echo_orchestrator...>`, `/slash`, `reply_to` ;
    - filtrage d'acquiescements triviaux et mentions entre humains seuls.
    """
    raw = content or ""
    try:
        from open_webui.utils.channels import extract_mentions, replace_mentions  # type: ignore

        raw_mentions = extract_mentions(raw)
        clean_text = replace_mentions(raw)
    except Exception:
        raw_mentions = _fallback_extract_mentions(raw)
        clean_text = _fallback_replace_mentions(raw)

    mentions = _normalize_extracted_mentions(raw_mentions, raw)

    mentioned_echo0 = any(
        m.get("id_type", "").upper() == "M"
        and ("echo_orchestrator" in m.get("id", "").lower() or m.get("id", "").lower() == "echo")
        for m in mentions
    ) or bool(_ECHO0_PLAIN_MENTION_RE.search(raw))

    mentioned_human = any(m.get("id_type", "").upper() == "U" for m in mentions)
    if not mentioned_human:
        for plain_match in _ANY_PLAIN_MENTION_RE.finditer(raw):
            token = plain_match.group(1).lower()
            if not re.match(r"^[eé]cho(?:#?0)?$", token):
                mentioned_human = True
                break

    has_slash_command = bool(_SLASH_COMMAND_RE.match(raw))

    reply_to_echo0 = False
    if isinstance(reply_to_meta, dict) and reply_to_meta:
        if reply_to_meta.get("is_echo0") is True:
            reply_to_echo0 = True
        elif (
            reply_to_meta.get("role") == "assistant"
            and not reply_to_meta.get("is_partner_echo")
        ):
            reply_to_echo0 = True

    direct_trigger_echo0 = bool(mentioned_echo0 or has_slash_command or reply_to_echo0)

    stripped = raw.strip()
    cleaned_ack = re.sub(r"[\s.!?,;:…\"\'()\[\]]+", " ", stripped).strip().lower()
    is_trivial_ack = False
    if not direct_trigger_echo0 and "?" not in stripped and len(stripped) <= 12:
        if not cleaned_ack or cleaned_ack in _TRIVIAL_ACKS or len(cleaned_ack) <= 6:
            is_trivial_ack = True

    skip_sentinel_echo0 = (not direct_trigger_echo0) and (
        is_trivial_ack or (mentioned_human and not mentioned_echo0)
    )

    return {
        "mentions": mentions,
        "mentioned_echo0": mentioned_echo0,
        "mentioned_human_or_other": mentioned_human,
        "has_slash_command": has_slash_command,
        "reply_to_echo0": reply_to_echo0,
        "direct_trigger_echo0": direct_trigger_echo0,
        "is_trivial_ack": is_trivial_ack,
        "skip_sentinel_echo0": skip_sentinel_echo0,
        "clean_text": clean_text,
    }
