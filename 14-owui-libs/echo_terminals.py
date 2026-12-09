# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Terminals
author: Wilfried BARNAVON
version: 6.42.4.1
description: Bibliothèque partagée d'initialisation de session, validation Vault SSH, client Worker terminal/SSH et synchronisation du registre echo_resources.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.42.4.1: Support mode='windows' (préfixe wint_*, délégation EchoDesktopHub ConPTY, agrégation windows_hub_reachable, verrou agent_locked=True forcé).
# 6.41.12.1: Ajout du paramètre signal_repeat (1..100) transmis dans payload["signal_repeat"] par worker_write_terminal.
# 6.38.1.1: Internationalisation echo.lib.terminals.* (_t_term, lang) et _load_and_validate_ssh_vault_account_with_code.
# 6.28.0.1: Routage SSOT resolve_terminal_worker_base_url (Coding vs Client), agrégation parallèle multi-workers et tolérance aux pannes partielles lors de la réconciliation.
# 6.26.12.1: Orientation MPSI SSH mise à jour vers 'Espace de travail → Coffre & Identité' dans load_and_validate_ssh_vault_account.

import asyncio
import json
import logging
import os
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

from echo_codex_git import CodexRepo
from echo_constants import (
    ECHO_CLIENT_WORKER_BASE_URL,
    ECHO_CODEX_WORKSPACES,
    ECHO_CODING_WORKER_BASE_URL,
    ECHO_GLOBAL_DOMAINS,
    ECHO_SESSION_DOMAINS,
    RESOURCE_TYPES,
    TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
    TERMINAL_DEFAULT_READ_LINES,
    TERMINAL_DEFAULT_WAIT_MS,
    TERMINAL_MAX_EXEC_TIMEOUT_SEC,
    TERMINAL_MAX_READ_LINES,
    TERMINAL_MAX_WAIT_MS,
    TERMINAL_SESSION_PREFIX_LOCAL,
    TERMINAL_SESSION_PREFIX_SSH,
    TERMINAL_SESSION_PREFIX_WINDOWS,
    TERMINAL_SESSION_STATUS,
    is_codex_workspace_versioned,
)
from echo_db_schema import DB_KIND_IDENTITY, DB_KIND_SESSION, ensure_db
from echo_desktop_hub import (
    DesktopAccessDeniedError,
    DesktopOfflineError,
    DesktopTerminalQuotaError,
    get_desktop_hub,
)
from echo_http import _get_global_client
from echo_paths import (
    get_echo_global_path,
    get_echo_identity_db_path,
    get_echo_session_path,
)
from echo_state_manager import EchoStateManager

try:
    import echo_i18n as _echo_i18n
except ImportError:
    _echo_i18n = None


_TERM_FALLBACK_EN: Dict[str, str] = {
    "echo.lib.terminals.ssh_account_id_required": (
        "❌ Parameter 'account_id' is required for an SSH target."
    ),
    "echo.lib.terminals.ssh_credentials_not_found": (
        "❌ SSH credentials not found for '{account_id}'. "
        "The Model MUST call list_identities(service='ssh') to check available accounts; "
        "if none matches, The User MUST configure it in 'Workspace → Identity Vault'."
    ),
    "echo.lib.terminals.ssh_config_corrupt_json": (
        "❌ Invalid SSH configuration (corrupted JSON) for '{account_id}'."
    ),
    "echo.lib.terminals.ssh_config_invalid": (
        "❌ Invalid SSH configuration for '{account_id}'."
    ),
    "echo.lib.terminals.ssh_config_missing_host_user": (
        "❌ Incomplete SSH configuration for '{account_id}' ('host' and 'user' required)."
    ),
    "echo.lib.terminals.ssh_invalid_port": (
        "❌ Invalid SSH port for '{account_id}': {port} (expected 1..65535)."
    ),
    "echo.lib.terminals.ssh_config_missing_auth": (
        "❌ Incomplete SSH configuration for '{account_id}': 'private_key' or 'password' required."
    ),
    "echo.lib.terminals.ssh_cert_requires_key": (
        "❌ Invalid SSH configuration for '{account_id}': 'certificate' requires 'private_key'."
    ),
    "echo.lib.terminals.invalid_mode": (
        "❌ Invalid terminal mode: {mode} (expected 'local', 'ssh', or 'windows')."
    ),
    "echo.lib.terminals.missing_session_context": (
        "❌ Missing session context (user_id / chat_id)."
    ),
    "echo.lib.terminals.ssh_credentials_invalid": "❌ Invalid SSH credentials.",
    "echo.lib.terminals.worker_create_error": (
        "Terminal creation error (HTTP {status_code}): {detail}"
    ),
    "echo.lib.terminals.worker_unreachable": "Service {worker_label} unreachable: {exc}",
    "echo.lib.terminals.worker_open_error": "Terminal open error: {exc}",
}


def _t_term(key: str, lang: Optional[str] = None, **kwargs: Any) -> str:
    """Traduit une clé echo.lib.terminals.* via echo_i18n avec repli anglais concis."""
    if _echo_i18n is not None:
        eff_lang = lang or _echo_i18n.resolve_backend_lang()
        translated = _echo_i18n.t(key, eff_lang, **kwargs)
        if translated != key:
            return translated
    template = _TERM_FALLBACK_EN.get(key)
    if template is not None:
        return template.format(**kwargs) if kwargs else template
    return key


TERMINAL_LOCKED_PAS_TEMPLATE = (
    "🔒 Session terminale '{name}' ({session_id}) verrouillée en lecture seule. "
    "Pour que le Modèle interagisse, L'Utilisateur DOIT déverrouiller la session '{name}' dans l'interface."
)

_TERMINAL_MIME = "application/x-echo-terminal"
logger = logging.getLogger(__name__)


def is_windows_terminal_session(session_id: Optional[str]) -> bool:
    """Retourne True si l'identifiant désigne une session PTY Windows (wint_*)."""
    return bool(session_id and str(session_id).strip().startswith(TERMINAL_SESSION_PREFIX_WINDOWS))


def format_terminal_locked_message(name: str, session_id: str) -> str:
    """Formate le message PAS imposé lorsqu'une session terminale est verrouillée en lecture seule."""
    safe_name = (name or "").strip() or session_id or "terminal"
    safe_sid = (session_id or "").strip() or "unknown"
    return TERMINAL_LOCKED_PAS_TEMPLATE.format(name=safe_name, session_id=safe_sid)


def _safe_ensure_db(path: str, kind: str) -> None:
    """Applique ensure_db de façon idempotente avec journalisation non bloquante."""
    try:
        rep = ensure_db(path, kind)
        if rep.get("status") in ("locked", "error"):
            print(f"[ECHO-ENV] ensure_db {kind} {rep}")
        elif rep.get("status") == "migrated":
            print(f"[ECHO-ENV] SQLite v3 migrated ({kind}): {rep.get('actions')}")
    except Exception as exc:
        print(f"[ECHO-ENV] ensure_db {kind} exception: {exc}")


def ensure_echo_session_environment(user_id: str, chat_id: Optional[str] = None) -> None:
    """Crée les domaines globaux/session, dépôts Git Codex et schémas SQLite v3 de manière idempotente."""
    if not user_id:
        return

    for domain in ECHO_GLOBAL_DOMAINS:
        try:
            domain_path = get_echo_global_path(user_id, domain)
            os.makedirs(domain_path, exist_ok=True)
            if domain == "files":
                try:
                    os.chmod(domain_path, 0o711)
                except OSError:
                    pass
        except Exception:
            pass

    _safe_ensure_db(get_echo_identity_db_path(user_id), DB_KIND_IDENTITY)

    if chat_id:
        for domain in ECHO_SESSION_DOMAINS:
            if domain == "db":
                continue
            try:
                domain_path = get_echo_session_path(user_id, chat_id, domain)
                os.makedirs(domain_path, exist_ok=True)
                if domain == "files":
                    try:
                        os.chmod(domain_path, 0o711)
                    except OSError:
                        pass
                if domain == "codex":
                    for ws in ECHO_CODEX_WORKSPACES.keys():
                        os.makedirs(os.path.join(domain_path, ws), exist_ok=True)
                        if is_codex_workspace_versioned(ws):
                            CodexRepo(user_id, chat_id, workspace=ws)
            except Exception:
                pass

        _safe_ensure_db(get_echo_session_path(user_id, chat_id, "db"), DB_KIND_SESSION)


def _parse_ssh_port(raw_port: Any) -> Optional[int]:
    """Parse et valide un port TCP SSH dans [1, 65535]."""
    if raw_port is None or raw_port == "":
        return 22
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def _classify_ssh_vault_error(err_msg: str) -> str:
    """Classifie une erreur de validation Vault SSH en error_code structuré."""
    low = (err_msg or "").lower()
    if any(
        kw in low
        for kw in (
            "required",
            "obligatoire",
            "obligatorio",
            "erforderlich",
            "obbligatorio",
            "obrigatório",
        )
    ):
        return "invalid_arguments"
    if any(
        kw in low
        for kw in (
            "not found",
            "introuvable",
            "no encontrad",
            "nicht gefunden",
            "non trovat",
            "não encontrad",
        )
    ):
        return "vault_account_not_found"
    return "vault_config_invalid"


def _load_and_validate_ssh_vault_account_with_code(
    user_id: str,
    account_id: str,
    lang: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """Charge et valide un compte SSH depuis l'Identity Vault en retournant (creds, err_msg, err_code)."""
    clean_acc = (account_id or "").strip()
    if not clean_acc:
        return (
            None,
            _t_term("echo.lib.terminals.ssh_account_id_required", lang),
            "invalid_arguments",
        )

    raw_creds = EchoStateManager(user_id=user_id).get_vault_credential("ssh", clean_acc)
    if not raw_creds:
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_credentials_not_found",
                lang,
                account_id=clean_acc,
            ),
            "vault_account_not_found",
        )

    try:
        creds = json.loads(raw_creds)
    except Exception:
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_config_corrupt_json",
                lang,
                account_id=clean_acc,
            ),
            "vault_config_invalid",
        )

    if not isinstance(creds, dict):
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_config_invalid",
                lang,
                account_id=clean_acc,
            ),
            "vault_config_invalid",
        )

    host = str(creds.get("host") or "").strip()
    user = str(creds.get("user") or "").strip()
    if not host or not user:
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_config_missing_host_user",
                lang,
                account_id=clean_acc,
            ),
            "vault_config_invalid",
        )

    port = _parse_ssh_port(creds.get("port"))
    if port is None:
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_invalid_port",
                lang,
                account_id=clean_acc,
                port=creds.get("port"),
            ),
            "vault_config_invalid",
        )

    password = str(creds.get("password") or "")
    private_key = str(creds.get("private_key") or "")
    certificate = str(creds.get("certificate") or "")
    description = str(creds.get("description") or "").strip()

    if not private_key.strip() and not password:
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_config_missing_auth",
                lang,
                account_id=clean_acc,
            ),
            "vault_config_invalid",
        )

    if certificate.strip() and not private_key.strip():
        return (
            None,
            _t_term(
                "echo.lib.terminals.ssh_cert_requires_key",
                lang,
                account_id=clean_acc,
            ),
            "vault_config_invalid",
        )

    return (
        {
            "account_id": clean_acc,
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "private_key": private_key,
            "certificate": certificate,
            "description": description,
        },
        None,
        None,
    )


def load_and_validate_ssh_vault_account(
    user_id: str,
    account_id: str,
    lang: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Charge et valide un compte SSH depuis l'Identity Vault sans exposer de secrets hors retour interne."""
    creds, err_msg, _ = _load_and_validate_ssh_vault_account_with_code(
        user_id, account_id, lang=lang
    )
    return creds, err_msg


_ORIG_LOAD_SSH_VAULT_FN = load_and_validate_ssh_vault_account


def list_user_ssh_vault_targets_sync(user_id: str) -> List[Dict[str, Any]]:
    """Liste les cibles SSH configurées dans identity.db (sans secret et sans créer de BDD fantôme)."""
    if not user_id or not os.path.exists(get_echo_identity_db_path(user_id)):
        return []

    rows = EchoStateManager(user_id=user_id).list_vault_credentials("ssh")
    targets: List[Dict[str, Any]] = []
    for account_id, raw_creds in rows:
        try:
            creds = json.loads(raw_creds) if raw_creds else {}
        except Exception:
            creds = {}
        if not isinstance(creds, dict):
            creds = {}
        port = _parse_ssh_port(creds.get("port")) or 22
        targets.append(
            {
                "account_id": str(account_id),
                "host": str(creds.get("host") or "").strip(),
                "port": port,
                "user": str(creds.get("user") or "").strip(),
                "description": str(creds.get("description") or "").strip(),
                "has_certificate": bool(str(creds.get("certificate") or "").strip()),
            }
        )
    targets.sort(key=lambda item: item["account_id"].lower())
    return targets


def _build_terminal_resource_fields(session_data: Dict[str, Any]) -> Dict[str, Any]:
    """Dérive les champs canoniques echo_resources depuis un TerminalSessionDict."""
    mode = str(session_data.get("mode") or "local").strip().lower()
    if mode not in ("local", "ssh", "windows"):
        mode = "local"
    account_id = str(session_data.get("account_id") or session_data.get("device_id") or "").strip()
    target = str(session_data.get("target") or ("local:/sandbox" if mode == "local" else "")).strip()
    name = str(session_data.get("name") or account_id or "Terminal").strip()
    alive = bool(session_data.get("alive", True))
    agent_locked = bool(session_data.get("agent_locked", False))

    if not alive:
        status = TERMINAL_SESSION_STATUS["CLOSED"]
    elif agent_locked:
        status = TERMINAL_SESSION_STATUS["ACTIVE_LOCKED"]
    else:
        status = TERMINAL_SESSION_STATUS["ACTIVE_UNLOCKED"]

    if mode == "local":
        storage_path = "local:/sandbox"
    elif mode == "windows":
        storage_path = f"windows://{account_id}"
    elif account_id and target:
        storage_path = f"ssh://{account_id} ({target})"
    elif account_id:
        storage_path = f"ssh://{account_id}"
    else:
        storage_path = f"ssh://{target}" if target else "ssh://"

    metadata = {
        "mode": mode,
        "account_id": account_id,
        "target": target,
        "agent_locked": agent_locked,
        "alive": alive,
    }
    return {
        "name": name,
        "status": status,
        "storage_path": storage_path,
        "metadata": metadata,
    }


def sync_terminal_resource_sync(
    user_id: str,
    chat_id: str,
    session_data: Dict[str, Any],
    message_id: Optional[str] = None,
) -> None:
    """Synchronise une session terminale active ou terminée dans echo_resources (session.db)."""
    if not user_id or not chat_id or not isinstance(session_data, dict):
        return
    session_id = str(session_data.get("id") or "").strip()
    if not session_id:
        return

    fields = _build_terminal_resource_fields(session_data)
    EchoStateManager(user_id=user_id, chat_id=chat_id).save_resource(
        id=session_id,
        name=fields["name"],
        resource_type=RESOURCE_TYPES["terminal"],
        item_type="terminal",
        status=fields["status"],
        mime=_TERMINAL_MIME,
        storage_path=fields["storage_path"],
        message_id=message_id,
        metadata=fields["metadata"],
    )


def mark_terminal_resource_closed_sync(user_id: str, chat_id: str, session_id: str) -> None:
    """Passe une session terminale en statut 'closed' dans echo_resources sans créer de BDD fantôme."""
    clean_sid = (session_id or "").strip()
    if not user_id or not chat_id or not clean_sid:
        return
    session_db_path = get_echo_session_path(user_id, chat_id, "db")
    if not os.path.exists(session_db_path):
        return

    sm = EchoStateManager(user_id=user_id, chat_id=chat_id)
    existing = sm.get_resource(clean_sid)
    if not existing or existing.get("resource_type") != RESOURCE_TYPES["terminal"]:
        return

    raw_meta = existing.get("metadata")
    meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    meta["alive"] = False
    sm.update_resource_fields(
        clean_sid,
        status=TERMINAL_SESSION_STATUS["CLOSED"],
        metadata=json.dumps(meta, ensure_ascii=False),
    )


def _reconcile_terminal_db_sync(
    user_id: str,
    chat_id: str,
    live_sessions: List[Dict[str, Any]],
    worker_reachable: bool,
    reachable_workers: Optional[Set[str]] = None,
    *,
    windows_hub_reachable: bool = True,
) -> None:
    """Réconcilie echo_resources (lecture seule d'abord, écriture uniquement si écart réel)."""
    session_db_path = get_echo_session_path(user_id, chat_id, "db")
    if not live_sessions and not os.path.exists(session_db_path):
        return

    sm = EchoStateManager(user_id=user_id, chat_id=chat_id)
    existing_rows: List[Dict[str, Any]] = []
    if os.path.exists(session_db_path):
        existing_rows = sm.get_resources(resource_type=RESOURCE_TYPES["terminal"])

    if not worker_reachable:
        return

    existing_by_id = {
        str(row.get("id")): row
        for row in existing_rows
        if isinstance(row, dict) and row.get("id")
    }
    live_by_id = {
        str(sess.get("id")): sess
        for sess in live_sessions
        if isinstance(sess, dict) and sess.get("id")
    }

    active_statuses = {
        TERMINAL_SESSION_STATUS["ACTIVE_UNLOCKED"],
        TERMINAL_SESSION_STATUS["ACTIVE_LOCKED"],
    }

    for sid, row in existing_by_id.items():
        if row.get("status") in active_statuses and sid not in live_by_id:
            row_meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            row_mode = row_meta.get("mode") if isinstance(row_meta.get("mode"), str) else None
            if is_windows_terminal_session(sid) or (row_mode and row_mode.strip().lower() == "windows"):
                if not windows_hub_reachable:
                    continue
            else:
                owner_url = resolve_terminal_worker_base_url(
                    session_id=sid,
                    mode=row_mode,
                )
                if reachable_workers is not None and owner_url not in reachable_workers:
                    continue
            mark_terminal_resource_closed_sync(user_id, chat_id, sid)

    for sid, sess in live_by_id.items():
        expected = _build_terminal_resource_fields(sess)
        row = existing_by_id.get(sid)
        if row is None:
            sync_terminal_resource_sync(user_id, chat_id, sess)
            continue
        row_meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        exp_meta = expected["metadata"]
        drift = (
            row.get("status") != expected["status"]
            or row.get("name") != expected["name"]
            or row.get("storage_path") != expected["storage_path"]
            or bool(row_meta.get("agent_locked")) != bool(exp_meta["agent_locked"])
            or bool(row_meta.get("alive")) != bool(exp_meta["alive"])
            or row_meta.get("mode") != exp_meta["mode"]
            or row_meta.get("account_id") != exp_meta["account_id"]
            or row_meta.get("target") != exp_meta["target"]
        )
        if drift:
            sync_terminal_resource_sync(user_id, chat_id, sess)


def resolve_terminal_worker_base_url(
    session_id: Optional[str] = None,
    mode: Optional[str] = None,
) -> str:
    """Résout l'URL de base du Worker terminal (Coding vs Client) selon le mode ou le préfixe."""
    clean_mode = (mode or "").strip().lower()
    clean_sid = (session_id or "").strip()
    if clean_mode == "ssh" or clean_sid.startswith(TERMINAL_SESSION_PREFIX_SSH):
        return ECHO_CLIENT_WORKER_BASE_URL
    if clean_mode == "local" or clean_sid.startswith(TERMINAL_SESSION_PREFIX_LOCAL):
        return ECHO_CODING_WORKER_BASE_URL
    return ECHO_CODING_WORKER_BASE_URL


def _worker_label_for_url(base_url: str) -> str:
    """Retourne le libellé métier du Worker correspondant à l'URL cible."""
    if base_url == ECHO_CLIENT_WORKER_BASE_URL:
        return "Client Worker"
    return "Coding Worker"


def _terminal_sort_key(item: Dict[str, Any]) -> Tuple[int, float, str]:
    """Clé de tri déterministe par created_at croissant puis id."""
    raw = item.get("created_at")
    if isinstance(raw, (int, float)):
        return (0, float(raw), str(item.get("id") or ""))
    if isinstance(raw, str) and raw.strip():
        return (1, 0.0, raw.strip())
    return (2, 0.0, str(item.get("id") or ""))


def _worker_headers(user_id: str, chat_id: str) -> Dict[str, str]:
    """Construit les en-têtes d'identification interne vers un Worker Terminal."""
    headers: Dict[str, str] = {}
    if user_id:
        headers["X-User-Id"] = str(user_id)
    if chat_id:
        headers["X-Session-Id"] = str(chat_id)
    return headers


def _extract_error_detail(response: httpx.Response) -> str:
    """Extrait un message d'erreur compact depuis une réponse HTTP du Worker."""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            msg = payload.get("error") or payload.get("detail") or payload.get("message")
            if msg:
                return str(msg)
    except Exception:
        pass
    return (response.text or "")[:300] or f"HTTP {response.status_code}"


def _build_locked_error_dict(response: httpx.Response, fallback_sid: str = "") -> Dict[str, Any]:
    """Traduit une réponse HTTP 423 du Worker en erreur normalisée terminal_locked."""
    sid = fallback_sid
    name = fallback_sid or "terminal"
    try:
        payload = response.json()
        if isinstance(payload, dict):
            sid = str(payload.get("session_id") or sid)
            name = str(payload.get("name") or name)
    except Exception:
        pass
    return {
        "status": "error",
        "error_code": "terminal_locked",
        "session_id": sid,
        "name": name,
        "agent_locked": True,
        "error": format_terminal_locked_message(name, sid),
    }


async def _fetch_single_worker_terminals(
    base_url: str,
    user_id: str,
    chat_id: str,
) -> Tuple[List[Dict[str, Any]], bool, Optional[str]]:
    """Interroge GET /api/terminals sur un Worker unique."""
    worker_label = _worker_label_for_url(base_url)
    try:
        client = await _get_global_client()
        response = await client.get(
            f"{base_url}/api/terminals",
            params={"user_id": user_id, "chat_id": chat_id},
            headers=_worker_headers(user_id, chat_id),
            timeout=10.0,
        )
        if response.status_code != 200:
            return (
                [],
                False,
                f"Erreur {worker_label} (HTTP {response.status_code}) : {_extract_error_detail(response)}",
            )
        data = response.json()
        items = data.get("items") if isinstance(data, dict) else []
        if not isinstance(items, list):
            items = []
        return [s for s in items if isinstance(s, dict)], True, None
    except httpx.RequestError as exc:
        return [], False, f"Service {worker_label} injoignable : {exc}"
    except Exception as exc:
        return [], False, f"Erreur lecture terminaux ({worker_label}) : {exc}"


async def _fetch_all_worker_terminals(
    user_id: str,
    chat_id: str,
    mode: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], bool, Optional[str], Set[str], bool]:
    """Interroge Coding Worker, Client Worker et Desktop Hub Windows et fusionne les sessions."""
    eff_mode = (mode or "").strip().lower() or None
    merged: List[Dict[str, Any]] = []
    reachable_workers: Set[str] = set()
    http_reachable = False
    errors: List[str] = []

    if eff_mode != "windows":
        worker_urls = (ECHO_CODING_WORKER_BASE_URL, ECHO_CLIENT_WORKER_BASE_URL)
        results = await asyncio.gather(
            *(_fetch_single_worker_terminals(url, user_id, chat_id) for url in worker_urls)
        )
        for url, (items, ok, err) in zip(worker_urls, results):
            if ok:
                http_reachable = True
                reachable_workers.add(url)
                merged.extend(items)
            elif err:
                errors.append(err)

    win_items: List[Dict[str, Any]] = []
    win_hub_ok = False
    try:
        win_items = get_desktop_hub().list_terminals(user_id, chat_id)
        win_hub_ok = True
        if win_items:
            merged.extend(win_items)
    except Exception as exc:
        errors.append(f"Erreur Desktop Hub : {exc}")

    merged.sort(key=_terminal_sort_key)
    any_reachable = win_hub_ok if eff_mode == "windows" else (http_reachable or bool(win_items))
    err_msg: Optional[str] = None
    if errors:
        err_msg = " ; ".join(errors)
        if any_reachable:
            logger.warning("[ECHO-TERMINALS] Récupération partielle des terminaux : %s", err_msg)
    return merged, any_reachable, err_msg, reachable_workers, win_hub_ok


async def _fetch_worker_terminals(
    user_id: str,
    chat_id: str,
) -> Tuple[List[Dict[str, Any]], bool, Optional[str]]:
    """Interroge GET /api/terminals en parallèle et retourne (sessions_actives, worker_reachable, err_msg)."""
    merged, any_reachable, err_msg, _, _ = await _fetch_all_worker_terminals(user_id, chat_id)
    return merged, any_reachable, err_msg


async def reconcile_chat_terminals_registry(user_id: str, chat_id: str) -> List[Dict[str, Any]]:
    """Interroge les Workers et réconcilie echo_resources sans jamais matérialiser de BDD fantôme."""
    live_sessions, worker_reachable, _, reachable_workers, win_hub_ok = await _fetch_all_worker_terminals(
        user_id,
        chat_id,
    )
    await asyncio.to_thread(
        _reconcile_terminal_db_sync,
        user_id,
        chat_id,
        live_sessions,
        worker_reachable,
        reachable_workers,
        windows_hub_reachable=win_hub_ok,
    )
    return live_sessions


async def worker_exec_in_terminal(
    user_id: str,
    chat_id: str,
    session_id: str,
    command: str,
    timeout_sec: int = TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
) -> Dict[str, Any]:
    """Exécute une commande shell dans une session terminale PTY existante via POST /api/terminals/{sid}/exec."""
    clean_sid = (session_id or "").strip()
    clean_cmd = (command or "").strip()
    if not clean_sid or not clean_cmd:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "session_id": clean_sid,
            "error": "❌ Les paramètres 'session_id' et 'command' sont obligatoires.",
        }

    try:
        safe_timeout = int(timeout_sec)
    except (TypeError, ValueError):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "session_id": clean_sid,
            "error": f"❌ timeout_sec doit être un entier compris entre 1 et {TERMINAL_MAX_EXEC_TIMEOUT_SEC}s.",
        }

    if not (1 <= safe_timeout <= TERMINAL_MAX_EXEC_TIMEOUT_SEC):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "session_id": clean_sid,
            "error": f"❌ timeout_sec ({safe_timeout}s) doit être compris entre 1 et {TERMINAL_MAX_EXEC_TIMEOUT_SEC}s.",
        }

    if is_windows_terminal_session(clean_sid):
        res_data = await get_desktop_hub().exec_in_terminal(
            user_id,
            chat_id,
            clean_sid,
            clean_cmd,
            timeout_sec=safe_timeout,
        )
        if res_data.get("error_code") == "terminal_locked":
            sess_name = str(res_data.get("name") or clean_sid)
            return {
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "session_id": clean_sid,
                "name": sess_name,
                "agent_locked": True,
                "error": format_terminal_locked_message(sess_name, clean_sid),
            }
        out = dict(res_data)
        if out.get("status") == "ok":
            out["status"] = "success"
        if isinstance(out.get("session"), dict):
            await asyncio.to_thread(sync_terminal_resource_sync, user_id, chat_id, out["session"])
        return out

    worker_url = resolve_terminal_worker_base_url(session_id=clean_sid)
    worker_label = _worker_label_for_url(worker_url)
    try:
        client = await _get_global_client()
        response = await client.post(
            f"{worker_url}/api/terminals/{clean_sid}/exec",
            json={"command": clean_cmd, "timeout": safe_timeout, "actor": "agent"},
            headers=_worker_headers(user_id, chat_id),
            timeout=float(safe_timeout) + 10.0,
        )
        if response.status_code == 423:
            return _build_locked_error_dict(response, clean_sid)
        if response.status_code == 404:
            return {
                "status": "error",
                "error_code": "not_found",
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        if response.status_code == 409:
            err_code = "terminal_closed"
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("error_code") in ("terminal_closed", "terminal_busy"):
                    err_code = str(payload["error_code"])
            except Exception:
                pass
            return {
                "status": "error",
                "error_code": err_code,
                "session_id": clean_sid,
                "error": _extract_error_detail(response),
            }
        if response.status_code != 200:
            return {
                "status": "error",
                "error_code": "worker_error",
                "session_id": clean_sid,
                "error": f"Erreur exécution terminal (HTTP {response.status_code}) : {_extract_error_detail(response)}",
            }

        res_data = response.json()
        if isinstance(res_data.get("session"), dict):
            await asyncio.to_thread(sync_terminal_resource_sync, user_id, chat_id, res_data["session"])
        return res_data
    except httpx.RequestError as exc:
        return {
            "status": "error",
            "error_code": "worker_unreachable",
            "session_id": clean_sid,
            "error": f"Service {worker_label} injoignable : {exc}",
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "worker_error",
            "session_id": clean_sid,
            "error": f"Erreur exécution terminal : {exc}",
        }


async def worker_open_terminal(
    user_id: str,
    chat_id: str,
    mode: str = "local",
    account_id: Optional[str] = None,
    name: Optional[str] = None,
    agent_locked: Optional[bool] = None,
    message_id: Optional[str] = None,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Ouvre une session terminale PTY (locale ou SSH) et la synchronise dans echo_resources."""
    eff_lang = lang or (
        _echo_i18n.resolve_backend_lang(user_id=user_id or None)
        if _echo_i18n is not None
        else "en"
    )
    clean_mode = (mode or "local").strip().lower()
    if clean_mode not in ("local", "ssh", "windows"):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "error": _t_term("echo.lib.terminals.invalid_mode", eff_lang, mode=mode),
        }
    if not user_id or not chat_id:
        return {
            "status": "error",
            "error_code": "missing_context",
            "error": _t_term("echo.lib.terminals.missing_session_context", eff_lang),
        }

    await asyncio.to_thread(ensure_echo_session_environment, user_id, chat_id)

    clean_acc = (account_id or "").strip()
    if clean_mode == "windows":
        if not clean_acc:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "error": "❌ Le paramètre 'device_id' (ou 'account_id') est obligatoire pour mode='windows'.",
            }
        dev = await asyncio.to_thread(
            lambda: EchoStateManager(user_id=user_id).get_desktop_device(clean_acc)
        )
        if dev is None or dev.get("revoked_at"):
            return {
                "status": "error",
                "error_code": "not_found",
                "error": f"❌ Poste Windows '{clean_acc}' introuvable ou révoqué.",
            }
        try:
            session_data = await get_desktop_hub().open_terminal(
                user_id,
                chat_id,
                clean_acc,
                name=(name or "").strip() or None,
            )
        except DesktopOfflineError as exc:
            return {
                "status": "error",
                "error_code": exc.error_code or "desktop_offline",
                "http_status": exc.status_code,
                "error": str(exc),
            }
        except DesktopAccessDeniedError as exc:
            return {
                "status": "error",
                "error_code": exc.error_code,
                "http_status": exc.status_code,
                "error": str(exc),
            }
        except DesktopTerminalQuotaError as exc:
            return {
                "status": "error",
                "error_code": "terminal_quota_exceeded",
                "http_status": 429,
                "error": f"❌ {exc}",
            }
        except Exception as exc:
            return {
                "status": "error",
                "error_code": "worker_error",
                "error": _t_term("echo.lib.terminals.worker_open_error", eff_lang, exc=exc),
            }
        session_data["agent_locked"] = True
        await asyncio.to_thread(sync_terminal_resource_sync, user_id, chat_id, session_data, message_id)
        return {"status": "success", "session": session_data}

    ssh_config: Optional[Dict[str, Any]] = None
    if clean_mode == "ssh":
        if load_and_validate_ssh_vault_account is _ORIG_LOAD_SSH_VAULT_FN:
            creds, err_msg, err_code = await asyncio.to_thread(
                _load_and_validate_ssh_vault_account_with_code,
                user_id,
                clean_acc,
                lang=eff_lang,
            )
        else:
            creds, err_msg = await asyncio.to_thread(
                load_and_validate_ssh_vault_account,
                user_id,
                clean_acc,
            )
            err_code = _classify_ssh_vault_error(err_msg or "") if err_msg else None
        if err_msg or not creds:
            final_err = err_msg or _t_term(
                "echo.lib.terminals.ssh_credentials_invalid", eff_lang
            )
            return {
                "status": "error",
                "error_code": err_code or _classify_ssh_vault_error(final_err),
                "error": final_err,
            }
        clean_acc = creds["account_id"]
        ssh_config = {
            "host": creds["host"],
            "port": creds["port"],
            "user": creds["user"],
            "password": creds["password"],
            "private_key": creds["private_key"],
            "certificate": creds["certificate"],
        }
        effective_name = (name or "").strip() or clean_acc
        effective_locked = True
    else:
        effective_name = (name or "").strip() or "Terminal"
        effective_locked = bool(agent_locked) if agent_locked is not None else False

    payload: Dict[str, Any] = {
        "user_id": user_id,
        "chat_id": chat_id,
        "mode": clean_mode,
        "name": effective_name,
        "account_id": clean_acc if clean_mode == "ssh" else "",
        "agent_locked": effective_locked,
    }
    if ssh_config is not None:
        payload["ssh_config"] = ssh_config

    worker_url = resolve_terminal_worker_base_url(mode=clean_mode)
    worker_label = _worker_label_for_url(worker_url)
    try:
        client = await _get_global_client()
        response = await client.post(
            f"{worker_url}/api/terminals",
            json=payload,
            headers=_worker_headers(user_id, chat_id),
            timeout=20.0,
        )
        if response.status_code == 429:
            return {
                "status": "error",
                "error_code": "terminal_quota_exceeded",
                "error": f"❌ {_extract_error_detail(response)}",
            }
        if response.status_code != 200:
            return {
                "status": "error",
                "error_code": "worker_error",
                "error": _t_term(
                    "echo.lib.terminals.worker_create_error",
                    eff_lang,
                    status_code=response.status_code,
                    detail=_extract_error_detail(response),
                ),
            }

        session_data = response.json()
        await asyncio.to_thread(sync_terminal_resource_sync, user_id, chat_id, session_data, message_id)
        return {"status": "success", "session": session_data}
    except httpx.RequestError as exc:
        return {
            "status": "error",
            "error_code": "worker_unreachable",
            "error": _t_term(
                "echo.lib.terminals.worker_unreachable",
                eff_lang,
                worker_label=worker_label,
                exc=exc,
            ),
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "worker_error",
            "error": _t_term("echo.lib.terminals.worker_open_error", eff_lang, exc=exc),
        }


async def worker_list_terminals(
    user_id: str,
    chat_id: str,
    lang: Optional[str] = None,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Liste les terminaux actifs d'une session et réconcilie le registre echo_resources."""
    eff_lang = lang or (
        _echo_i18n.resolve_backend_lang(user_id=user_id or None)
        if _echo_i18n is not None
        else "en"
    )
    if not user_id or not chat_id:
        return {
            "status": "error",
            "error_code": "missing_context",
            "items": [],
            "count": 0,
            "error": _t_term("echo.lib.terminals.missing_session_context", eff_lang),
        }

    live_sessions, worker_reachable, err_msg, reachable_workers, win_hub_ok = await _fetch_all_worker_terminals(
        user_id,
        chat_id,
        mode=mode,
    )
    await asyncio.to_thread(
        _reconcile_terminal_db_sync,
        user_id,
        chat_id,
        live_sessions,
        worker_reachable,
        reachable_workers,
        windows_hub_reachable=win_hub_ok,
    )
    if not worker_reachable:
        final_err = err_msg or _t_term(
            "echo.lib.terminals.worker_unreachable",
            eff_lang,
            worker_label="Terminal Worker",
            exc="unreachable",
        )
        low_err = final_err.lower()
        err_code = (
            "worker_unreachable"
            if ("injoignable" in low_err or "unreachable" in low_err)
            else "worker_error"
        )
        return {
            "status": "error",
            "error_code": err_code,
            "items": [],
            "count": 0,
            "error": final_err,
        }
    result: Dict[str, Any] = {"status": "success", "items": live_sessions, "count": len(live_sessions)}
    if err_msg:
        result["warning"] = err_msg
    return result


async def worker_read_terminal(
    session_id: str,
    tail_lines: int = TERMINAL_DEFAULT_READ_LINES,
    since_cursor: int = 0,
) -> Dict[str, Any]:
    """Lit la sortie nettoyée (sans ANSI) d'une session terminale interactive."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return {"status": "error", "error_code": "invalid_arguments", "error": "❌ Le paramètre 'session_id' est obligatoire."}

    safe_tail = max(1, min(int(tail_lines or TERMINAL_DEFAULT_READ_LINES), TERMINAL_MAX_READ_LINES))
    safe_cursor = max(0, int(since_cursor or 0))
    if is_windows_terminal_session(clean_sid):
        res = get_desktop_hub().read_terminal_buffer(
            clean_sid,
            tail_lines=safe_tail,
            since_cursor=safe_cursor,
        )
        if res.get("status") == "error" or res.get("ok") is False:
            return {
                "status": "error",
                "error_code": res.get("error_code") or "not_found",
                "session_id": clean_sid,
                "error": res.get("error") or f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        return {
            "status": "success",
            "text": res.get("text", ""),
            "output": res.get("output", res.get("text", "")),
            "cursor": res.get("cursor", 0),
            "truncated": bool(res.get("truncated")),
            "total_buffered_bytes": res.get("total_buffered_bytes", 0),
            "session": res.get("session") or {},
        }

    worker_url = resolve_terminal_worker_base_url(session_id=clean_sid)
    worker_label = _worker_label_for_url(worker_url)

    try:
        client = await _get_global_client()
        response = await client.get(
            f"{worker_url}/api/terminals/{clean_sid}/buffer",
            params={"tail_lines": safe_tail, "since_cursor": safe_cursor},
            timeout=15.0,
        )
        if response.status_code == 404:
            return {
                "status": "error",
                "error_code": "not_found",
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        if response.status_code != 200:
            return {
                "status": "error",
                "error_code": "worker_error",
                "session_id": clean_sid,
                "error": f"Erreur lecture terminal (HTTP {response.status_code}) : {_extract_error_detail(response)}",
            }
        data = response.json()
        return {"status": "success", **data}
    except httpx.RequestError as exc:
        return {"status": "error", "error_code": "worker_unreachable", "session_id": clean_sid, "error": f"Service {worker_label} injoignable : {exc}"}
    except Exception as exc:
        return {"status": "error", "error_code": "worker_error", "session_id": clean_sid, "error": f"Erreur lecture terminal : {exc}"}


async def worker_write_terminal(
    session_id: str,
    input_text: Optional[str] = None,
    actor: str = "agent",
    append_newline: bool = True,
    signal: Optional[str] = None,
    signal_repeat: int = 1,
    wait_ms: int = TERMINAL_DEFAULT_WAIT_MS,
) -> Dict[str, Any]:
    """Envoie une entrée ou un signal à un terminal (traduit HTTP 423 en terminal_locked PAS)."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return {"status": "error", "error_code": "invalid_arguments", "error": "❌ Le paramètre 'session_id' est obligatoire."}

    safe_wait = max(0, min(int(wait_ms if wait_ms is not None else TERMINAL_DEFAULT_WAIT_MS), TERMINAL_MAX_WAIT_MS))
    payload: Dict[str, Any] = {
        "actor": (actor or "agent").strip().lower(),
        "input": input_text,
        "append_newline": bool(append_newline),
        "signal": signal,
        "wait_ms": safe_wait,
    }
    if signal is not None:
        try:
            safe_repeat = max(1, min(int(signal_repeat if signal_repeat is not None else 1), 100))
        except (TypeError, ValueError):
            safe_repeat = 1
        payload["signal_repeat"] = safe_repeat

    if is_windows_terminal_session(clean_sid):
        res = await get_desktop_hub().write_terminal_input(
            clean_sid,
            input_text=input_text,
            actor=payload["actor"],
            append_newline=bool(append_newline),
            signal=signal,
            signal_repeat=payload.get("signal_repeat", 1),
            wait_ms=safe_wait,
        )
        if res.get("error_code") == "terminal_locked":
            sess_name = str(res.get("name") or clean_sid)
            return {
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "session_id": clean_sid,
                "name": sess_name,
                "agent_locked": True,
                "error": format_terminal_locked_message(sess_name, clean_sid),
            }
        if res.get("status") == "error" or res.get("ok") is False:
            return {
                "status": "error",
                "error_code": res.get("error_code") or "worker_error",
                "http_status": res.get("http_status", 400),
                "session_id": clean_sid,
                "error": res.get("error") or "Erreur écriture terminal.",
            }
        return {
            "status": "success",
            "session": res.get("session") or {},
            "text": res.get("text") if "text" in res else res.get("output", ""),
            "output": res.get("output", ""),
            "cursor": res.get("cursor", 0),
            "truncated": bool(res.get("truncated")),
        }

    worker_url = resolve_terminal_worker_base_url(session_id=clean_sid)
    worker_label = _worker_label_for_url(worker_url)

    try:
        client = await _get_global_client()
        response = await client.post(
            f"{worker_url}/api/terminals/{clean_sid}/input",
            json=payload,
            timeout=max(15.0, (safe_wait / 1000.0) + 10.0),
        )
        if response.status_code == 423:
            return _build_locked_error_dict(response, clean_sid)
        if response.status_code == 404:
            return {
                "status": "error",
                "error_code": "not_found",
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        if response.status_code == 409:
            return {
                "status": "error",
                "error_code": "terminal_closed",
                "session_id": clean_sid,
                "error": _extract_error_detail(response),
            }
        if response.status_code != 200:
            return {
                "status": "error",
                "error_code": "worker_error",
                "session_id": clean_sid,
                "error": f"Erreur écriture terminal (HTTP {response.status_code}) : {_extract_error_detail(response)}",
            }
        return response.json()
    except httpx.RequestError as exc:
        return {"status": "error", "error_code": "worker_unreachable", "session_id": clean_sid, "error": f"Service {worker_label} injoignable : {exc}"}
    except Exception as exc:
        return {"status": "error", "error_code": "worker_error", "session_id": clean_sid, "error": f"Erreur écriture terminal : {exc}"}


async def worker_set_terminal_lock(
    user_id: str,
    chat_id: str,
    session_id: str,
    agent_locked: bool,
) -> Dict[str, Any]:
    """Met à jour le verrou agent_locked sur le Worker et synchronise echo_resources."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return {"status": "error", "error_code": "invalid_arguments", "error": "❌ Le paramètre 'session_id' est obligatoire."}

    if is_windows_terminal_session(clean_sid):
        res = await get_desktop_hub().set_terminal_lock(
            user_id,
            chat_id,
            clean_sid,
            bool(agent_locked),
        )
        if isinstance(res, dict) and res.get("status") == "error":
            return res
        await asyncio.to_thread(sync_terminal_resource_sync, user_id, chat_id, res)
        return {"status": "success", "session": res}

    worker_url = resolve_terminal_worker_base_url(session_id=clean_sid)
    worker_label = _worker_label_for_url(worker_url)
    try:
        client = await _get_global_client()
        response = await client.patch(
            f"{worker_url}/api/terminals/{clean_sid}/lock",
            json={"agent_locked": bool(agent_locked)},
            headers=_worker_headers(user_id, chat_id),
            timeout=10.0,
        )
        if response.status_code == 404:
            return {
                "status": "error",
                "error_code": "not_found",
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        if response.status_code != 200:
            return {
                "status": "error",
                "error_code": "worker_error",
                "session_id": clean_sid,
                "error": f"Erreur verrou terminal (HTTP {response.status_code}) : {_extract_error_detail(response)}",
            }
        session_data = response.json()
        await asyncio.to_thread(sync_terminal_resource_sync, user_id, chat_id, session_data)
        return {"status": "success", "session": session_data}
    except httpx.RequestError as exc:
        return {"status": "error", "error_code": "worker_unreachable", "session_id": clean_sid, "error": f"Service {worker_label} injoignable : {exc}"}
    except Exception as exc:
        return {"status": "error", "error_code": "worker_error", "session_id": clean_sid, "error": f"Erreur verrou terminal : {exc}"}


async def worker_close_terminal(
    user_id: str,
    chat_id: str,
    session_id: str,
    actor: str = "agent",
) -> Dict[str, Any]:
    """Termine une session terminale (gère 423 si actor='agent') et marque closed dans echo_resources."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return {"status": "error", "error_code": "invalid_arguments", "error": "❌ Le paramètre 'session_id' est obligatoire."}

    clean_actor = (actor or "agent").strip().lower()
    if is_windows_terminal_session(clean_sid):
        res = await get_desktop_hub().close_terminal(
            user_id,
            chat_id,
            clean_sid,
            actor=clean_actor,
        )
        if res.get("error_code") == "terminal_locked":
            sess_name = str(res.get("name") or clean_sid)
            return {
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "session_id": clean_sid,
                "name": sess_name,
                "agent_locked": True,
                "error": format_terminal_locked_message(sess_name, clean_sid),
            }
        if res.get("error_code") == "not_found":
            await asyncio.to_thread(mark_terminal_resource_closed_sync, user_id, chat_id, clean_sid)
            return {
                "status": "terminated",
                "id": clean_sid,
                "already_closed": True,
            }
        if res.get("status") == "error":
            return res
        await asyncio.to_thread(mark_terminal_resource_closed_sync, user_id, chat_id, clean_sid)
        return {
            "status": res.get("status", "terminated"),
            "id": res.get("id", clean_sid),
            "already_closed": bool(res.get("already_closed")),
        }

    worker_url = resolve_terminal_worker_base_url(session_id=clean_sid)
    worker_label = _worker_label_for_url(worker_url)
    try:
        client = await _get_global_client()
        response = await client.delete(
            f"{worker_url}/api/terminals/{clean_sid}",
            params={"actor": clean_actor},
            headers=_worker_headers(user_id, chat_id),
            timeout=15.0,
        )
        if response.status_code == 423:
            return _build_locked_error_dict(response, clean_sid)
        if response.status_code == 404:
            await asyncio.to_thread(mark_terminal_resource_closed_sync, user_id, chat_id, clean_sid)
            return {
                "status": "terminated",
                "id": clean_sid,
                "already_closed": True,
            }
        if response.status_code != 200:
            return {
                "status": "error",
                "error_code": "worker_error",
                "session_id": clean_sid,
                "error": f"Erreur fermeture terminal (HTTP {response.status_code}) : {_extract_error_detail(response)}",
            }

        await asyncio.to_thread(mark_terminal_resource_closed_sync, user_id, chat_id, clean_sid)
        data = response.json()
        return {
            "status": data.get("status", "terminated"),
            "id": data.get("id", clean_sid),
            "already_closed": False,
        }
    except httpx.RequestError as exc:
        return {"status": "error", "error_code": "worker_unreachable", "session_id": clean_sid, "error": f"Service {worker_label} injoignable : {exc}"}
    except Exception as exc:
        return {"status": "error", "error_code": "worker_error", "session_id": clean_sid, "error": f"Erreur fermeture terminal : {exc}"}
