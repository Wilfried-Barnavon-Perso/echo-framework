# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO SFTP Manager
author: Wilfried BARNAVON
version: 6.69.0.1
description: Client SFTP serveur pour opérations distantes et transferts Codex.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.0.1: Branchement sur get_codex_transfer_limits et contrôle atomique max_file_bytes (413 file_too_large) en upload SFTP fichier unique.
# 6.52.9.2: Propagation paresseuse de known_sub_sids vers scope_subagent_sandbox_path en écriture SFTP et capture ValueError dans le try existant.
# 6.52.9.1: Propagation de group_id dans _sftp_download_directory_to_codex, sftp_download_to_codex et sftp_upload_from_codex vers scope_subagent_sandbox_path.
# 6.44.3.1: Résolution unifiée du dossier cible en download/upload récursif (création sous-dossier si cible existante de nom différent, conflit 409 si fichier).
# 6.44.2.1: Support récursif (fichiers et répertoires) download/upload SFTP avec factorisation streaming, limites par workspace et commit Dulwich groupé.

import asyncio
import os
import posixpath
import uuid
from typing import Any, Dict, Optional

import httpx
from dulwich import porcelain

from echo_aec import EchoAEC
from echo_codex_git import (
    CodexPathConflictError,
    CodexRepo,
    _open_regular_file_ro,
    sync_codex_registry_save,
)
from echo_constants import (
    ECHO_CLIENT_WORKER_BASE_URL,
    ECHO_CODEX_WORKSPACES,
    SFTP_CHUNK_BYTES,
    SFTP_LIST_MAX_ENTRIES,
    SFTP_OP_TIMEOUT_SEC,
    SFTP_TRANSFER_TIMEOUT_SEC,
    get_codex_transfer_limits,
    is_codex_workspace_generic_writable,
)
from echo_http import get_internal_http_client
from echo_paths import (
    get_codex_lock,
    sanitize_echo_id,
    scope_subagent_sandbox_path,
)
from echo_state_manager import EchoStateManager
from echo_terminals import (
    _extract_error_detail,
    _load_and_validate_ssh_vault_account_with_code,
    _worker_headers,
    check_remote_permission_sync,
    get_ssh_host_capabilities_sync,
    sync_ssh_host_capabilities_to_registry_sync,
)


def _load_known_sub_sids_for_sftp_write(
    user_id: str,
    chat_id: str,
    path: str,
    sub_sid: str,
    group_id: str,
) -> Optional[list[str]]:
    """Charge paresseusement les sub_sid connus uniquement si le premier segment cible un dossier potentiellement étranger."""
    if not user_id or not chat_id or not sub_sid or not path:
        return None
    first_seg = str(path).replace("\\", "/").lstrip("/").split("/", 1)[0]
    if (
        not first_seg
        or first_seg == sub_sid
        or first_seg == group_id
        or first_seg.startswith("phx_")
    ):
        return None
    try:
        from echo_subagent_hub import _list_known_sub_sids
        state = EchoStateManager(user_id=user_id, chat_id=chat_id)
        return _list_known_sub_sids(state, chat_id)
    except Exception:
        return None


def _get_sftp_workspace_limits(ws: str) -> tuple[int, int, int]:
    """Retourne (max_files, max_file_bytes, max_total_bytes) du workspace."""
    return get_codex_transfer_limits(ws)


def _translate_worker_error(
    response: httpx.Response,
    default_code: str = "worker_error",
) -> Dict[str, Any]:
    """Traduit une réponse HTTP d'erreur du Client Worker en dict normalisé."""
    err_code = default_code
    err_msg = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            raw_code = payload.get("error_code")
            if raw_code:
                err_code = str(raw_code)
            raw_msg = payload.get("error") or payload.get("detail")
            if raw_msg:
                err_msg = str(raw_msg)
    except Exception:
        pass
    if not err_msg:
        err_msg = _extract_error_detail(response)
    return {
        "status": "error",
        "error_code": err_code,
        "http_status": response.status_code,
        "error": err_msg,
    }


def _validate_ctx_and_account(
    user_id: str,
    chat_id: str,
    account_id: str,
) -> tuple[str, str, str, Optional[Dict[str, Any]]]:
    safe_uid = sanitize_echo_id((user_id or "").strip(), fallback="")
    safe_cid = sanitize_echo_id((chat_id or "").strip(), fallback="")
    if not safe_uid or not safe_cid:
        return (
            "",
            "",
            "",
            {
                "status": "error",
                "error_code": "missing_context",
                "http_status": 400,
                "error": "❌ Contexte session manquant (user_id / chat_id).",
            },
        )
    clean_acc = (account_id or "").strip()
    if not clean_acc:
        return (
            "",
            "",
            "",
            {
                "status": "error",
                "error_code": "invalid_arguments",
                "http_status": 400,
                "error": "❌ Le paramètre 'account_id' est obligatoire.",
            },
        )
    return safe_uid, safe_cid, clean_acc, None


async def _ensure_sftp_session(
    user_id: str,
    chat_id: str,
    account_id: str,
    lang: Optional[str] = None,
) -> tuple[Optional[str], str, str, Optional[Dict[str, Any]]]:
    """Résout le Vault SSH et ouvre/réutilise une session SFTP Worker."""
    safe_uid = sanitize_echo_id((user_id or "").strip(), fallback="")
    safe_cid = sanitize_echo_id((chat_id or "").strip(), fallback="")
    clean_acc = (account_id or "").strip()
    cached_caps = await asyncio.to_thread(
        get_ssh_host_capabilities_sync, safe_uid, clean_acc
    )
    if cached_caps is not None and cached_caps.get("sftp") is False:
        ssh_hint = (
            "disponible via manage_terminal"
            if cached_caps.get("ssh")
            else "également indisponible"
        )
        return (
            None,
            clean_acc,
            "",
            {
                "status": "error",
                "error_code": "sftp_unsupported",
                "http_status": 409,
                "capabilities": cached_caps,
                "error": (
                    f"❌ Le protocole SFTP n'est pas supporté sur "
                    f"'{clean_acc}' (shell SSH {ssh_hint})."
                ),
            },
        )

    creds, err_msg, err_code = await asyncio.to_thread(
        _load_and_validate_ssh_vault_account_with_code,
        user_id,
        account_id,
        lang=lang,
    )
    if err_msg or not creds:
        code = err_code or "ssh_credentials_invalid"
        status = 404 if code == "vault_account_not_found" else 400
        return (
            None,
            "",
            "",
            {
                "status": "error",
                "error_code": code,
                "http_status": status,
                "error": err_msg or "❌ Identifiants SSH invalides.",
            },
        )

    payload = {
        "account_id": creds["account_id"],
        "ssh_config": {
            "host": creds["host"],
            "port": creds["port"],
            "user": creds["user"],
            "password": creds["password"],
            "private_key": creds["private_key"],
            "certificate": creds["certificate"],
        },
    }
    try:
        client = get_internal_http_client()
        response = await client.post(
            f"{ECHO_CLIENT_WORKER_BASE_URL}/api/sftp/connect",
            json=payload,
            headers=_worker_headers(user_id, chat_id),
            timeout=20.0,
        )
    except httpx.RequestError as exc:
        return (
            None,
            "",
            "",
            {
                "status": "error",
                "error_code": "worker_unreachable",
                "http_status": 503,
                "error": f"Service Client Worker injoignable : {exc}",
            },
        )
    except Exception as exc:
        return (
            None,
            "",
            "",
            {
                "status": "error",
                "error_code": "worker_error",
                "http_status": 500,
                "error": f"Erreur connexion SFTP : {exc}",
            },
        )

    if response.status_code == 429:
        return (
            None,
            "",
            "",
            _translate_worker_error(
                response, default_code="sftp_quota_exceeded"
            ),
        )
    if response.status_code != 200:
        return None, "", "", _translate_worker_error(response)

    data = response.json()
    sftp_sid = str((data or {}).get("id") or "").strip()
    if not sftp_sid:
        return (
            None,
            "",
            "",
            {
                "status": "error",
                "error_code": "worker_error",
                "http_status": 502,
                "error": "Réponse /api/sftp/connect invalide (id manquant).",
            },
        )
    acc = str(creds["account_id"])
    default_target = f"{creds['user']}@{creds['host']}:{creds['port']}"
    target = str((data or {}).get("target") or default_target).strip()
    if cached_caps is None and acc != clean_acc:
        cached_caps = await asyncio.to_thread(
            get_ssh_host_capabilities_sync, safe_uid, acc
        )
    if cached_caps is not None:
        try:
            await asyncio.to_thread(
                sync_ssh_host_capabilities_to_registry_sync,
                safe_uid,
                safe_cid,
                acc,
                target,
                cached_caps,
            )
        except Exception:
            pass
    return sftp_sid, acc, target, None


async def _call_sftp_json_op(
    user_id: str,
    chat_id: str,
    account_id: str,
    op_name: str,
    payload: Dict[str, Any],
    permission_key: str,
    actor: str = "agent",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Exécute une opération JSON SFTP avec garde RBAC et 1 retry 404."""
    safe_uid, safe_cid, clean_acc, ctx_err = _validate_ctx_and_account(
        user_id, chat_id, account_id
    )
    if ctx_err is not None:
        return ctx_err

    denied = await asyncio.to_thread(
        check_remote_permission_sync,
        safe_uid,
        safe_cid,
        permission_key,
        actor=actor,
        session_id="",
        name=clean_acc,
    )
    if denied is not None:
        return denied

    client = get_internal_http_client()
    for attempt in range(2):
        sftp_sid, acc, target, conn_err = await _ensure_sftp_session(
            safe_uid, safe_cid, clean_acc, lang=lang
        )
        if conn_err is not None or not sftp_sid:
            return conn_err or {
                "status": "error",
                "error_code": "worker_error",
                "http_status": 502,
                "error": "Session SFTP indisponible.",
            }
        try:
            response = await client.post(
                f"{ECHO_CLIENT_WORKER_BASE_URL}/api/sftp/{sftp_sid}/{op_name}",
                json=payload,
                headers=_worker_headers(safe_uid, safe_cid),
                timeout=SFTP_OP_TIMEOUT_SEC,
            )
        except httpx.RequestError as exc:
            return {
                "status": "error",
                "error_code": "worker_unreachable",
                "http_status": 503,
                "error": f"Service Client Worker injoignable : {exc}",
            }
        except Exception as exc:
            return {
                "status": "error",
                "error_code": "worker_error",
                "http_status": 500,
                "error": f"Erreur opération SFTP ({op_name}) : {exc}",
            }

        if response.status_code == 404 and attempt == 0:
            try:
                err_body = response.json()
            except Exception:
                err_body = {}
            if (
                isinstance(err_body, dict)
                and err_body.get("error_code") == "not_found"
            ):
                continue

        if response.status_code != 200:
            return _translate_worker_error(response)

        resp_json = response.json()
        out: Dict[str, Any] = {"account_id": acc, "target": target}
        if isinstance(resp_json, dict):
            out.update(resp_json)
        out["status"] = "success"
        return out

    return {
        "status": "error",
        "error_code": "not_found",
        "http_status": 404,
        "error": "Session SFTP introuvable après reconnexion.",
    }


async def sftp_list(
    user_id: str,
    chat_id: str,
    account_id: str,
    remote_path: str = ".",
    actor: str = "agent",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Liste le contenu d'un répertoire distant via SFTP (droit sftp_ro)."""
    return await _call_sftp_json_op(
        user_id=user_id,
        chat_id=chat_id,
        account_id=account_id,
        op_name="list",
        payload={"path": (remote_path or ".").strip() or "."},
        permission_key="sftp_ro",
        actor=actor,
        lang=lang,
    )


async def sftp_stat(
    user_id: str,
    chat_id: str,
    account_id: str,
    remote_path: str,
    actor: str = "agent",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Retourne les métadonnées d'un chemin distant SFTP (droit sftp_ro)."""
    clean_remote = (remote_path or "").strip()
    if not clean_remote:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Le paramètre 'remote_path' est obligatoire.",
        }
    return await _call_sftp_json_op(
        user_id=user_id,
        chat_id=chat_id,
        account_id=account_id,
        op_name="stat",
        payload={"path": clean_remote},
        permission_key="sftp_ro",
        actor=actor,
        lang=lang,
    )


async def sftp_mkdir(
    user_id: str,
    chat_id: str,
    account_id: str,
    remote_path: str,
    parents: bool = False,
    actor: str = "agent",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Crée un répertoire distant SFTP (droit sftp_rw)."""
    clean_remote = (remote_path or "").strip()
    if not clean_remote:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Le paramètre 'remote_path' est obligatoire.",
        }
    return await _call_sftp_json_op(
        user_id=user_id,
        chat_id=chat_id,
        account_id=account_id,
        op_name="mkdir",
        payload={"path": clean_remote, "parents": bool(parents)},
        permission_key="sftp_rw",
        actor=actor,
        lang=lang,
    )


async def sftp_rename(
    user_id: str,
    chat_id: str,
    account_id: str,
    old_path: str,
    new_path: str,
    actor: str = "agent",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Renomme ou déplace une ressource distante SFTP (droit sftp_rw)."""
    clean_old = (old_path or "").strip()
    clean_new = (new_path or "").strip()
    if not clean_old or not clean_new:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Les paramètres 'old_path' et 'new_path' sont requis.",
        }
    return await _call_sftp_json_op(
        user_id=user_id,
        chat_id=chat_id,
        account_id=account_id,
        op_name="rename",
        payload={"old_path": clean_old, "new_path": clean_new},
        permission_key="sftp_rw",
        actor=actor,
        lang=lang,
    )


async def sftp_delete(
    user_id: str,
    chat_id: str,
    account_id: str,
    remote_path: str,
    recursive: bool = False,
    actor: str = "agent",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Supprime un fichier ou répertoire distant SFTP (droit sftp_rw)."""
    clean_remote = (remote_path or "").strip()
    if not clean_remote:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Le paramètre 'remote_path' est obligatoire.",
        }
    return await _call_sftp_json_op(
        user_id=user_id,
        chat_id=chat_id,
        account_id=account_id,
        op_name="delete",
        payload={"path": clean_remote, "recursive": bool(recursive)},
        permission_key="sftp_rw",
        actor=actor,
        lang=lang,
    )


async def sftp_close_session(
    user_id: str,
    chat_id: str,
    sftp_session_id: str,
) -> Dict[str, Any]:
    """Ferme explicitement une session SFTP côté Client Worker."""
    safe_uid = sanitize_echo_id((user_id or "").strip(), fallback="")
    safe_cid = sanitize_echo_id((chat_id or "").strip(), fallback="")
    clean_sid = (sftp_session_id or "").strip()
    if not safe_uid or not safe_cid or not clean_sid:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ user_id, chat_id et sftp_session_id sont requis.",
        }
    try:
        client = get_internal_http_client()
        response = await client.delete(
            f"{ECHO_CLIENT_WORKER_BASE_URL}/api/sftp/{clean_sid}",
            headers=_worker_headers(safe_uid, safe_cid),
            timeout=15.0,
        )
    except httpx.RequestError as exc:
        return {
            "status": "error",
            "error_code": "worker_unreachable",
            "http_status": 503,
            "error": f"Service Client Worker injoignable : {exc}",
        }
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "worker_error",
            "http_status": 500,
            "error": f"Erreur fermeture session SFTP : {exc}",
        }

    if response.status_code != 200:
        return _translate_worker_error(response)
    data = response.json()
    return {
        "status": data.get("status", "terminated")
        if isinstance(data, dict)
        else "terminated",
        "id": clean_sid,
    }


async def _stream_download_single_file(
    client: httpx.AsyncClient,
    safe_uid: str,
    safe_cid: str,
    clean_acc: str,
    remote_file: str,
    dest_abs: str,
    max_file_bytes: int,
    lang: Optional[str] = None,
) -> tuple[bool, int, str, str, Optional[Dict[str, Any]]]:
    """Streame un fichier distant SFTP vers dest_abs (atomique + retry 404)."""
    written = 0
    acc = clean_acc
    target = ""
    tmp_path: Optional[str] = None
    completed = False

    try:
        for attempt in range(2):
            sftp_sid, acc, target, conn_err = await _ensure_sftp_session(
                safe_uid, safe_cid, clean_acc, lang=lang
            )
            if conn_err is not None or not sftp_sid:
                return (
                    False,
                    0,
                    acc,
                    target,
                    conn_err
                    or {
                        "status": "error",
                        "error_code": "worker_error",
                        "http_status": 502,
                        "error": "Session SFTP indisponible.",
                    },
                )

            dl_url = (
                f"{ECHO_CLIENT_WORKER_BASE_URL}/api/sftp/{sftp_sid}/download"
            )
            try:
                async with client.stream(
                    "GET",
                    dl_url,
                    params={"path": remote_file},
                    headers=_worker_headers(safe_uid, safe_cid),
                    timeout=SFTP_TRANSFER_TIMEOUT_SEC,
                ) as resp:
                    if resp.status_code == 404 and attempt == 0:
                        await resp.aread()
                        try:
                            err_body = resp.json()
                        except Exception:
                            err_body = {}
                        if (
                            isinstance(err_body, dict)
                            and err_body.get("error_code") == "not_found"
                        ):
                            continue
                        return (
                            False,
                            0,
                            acc,
                            target,
                            _translate_worker_error(resp),
                        )

                    if resp.status_code != 200:
                        await resp.aread()
                        err = _translate_worker_error(resp)
                        if err.get("error_code") == "sftp_is_directory":
                            err["error"] = (
                                "Impossible de télécharger un répertoire "
                                "(utiliser recursive=True)."
                            )
                        return False, 0, acc, target, err

                    raw_len = resp.headers.get("X-File-Size")
                    if raw_len is not None:
                        try:
                            if int(raw_len) > max_file_bytes:
                                return (
                                    False,
                                    0,
                                    acc,
                                    target,
                                    {
                                        "status": "error",
                                        "error_code": "file_too_large",
                                        "http_status": 413,
                                        "error": (
                                            "Fichier trop volumineux "
                                            f"(> {max_file_bytes} octets)."
                                        ),
                                    },
                                )
                        except (TypeError, ValueError):
                            pass

                    tmp_name = f".sftp_tmp_{uuid.uuid4().hex}"
                    tmp_path = os.path.join(
                        os.path.dirname(dest_abs), tmp_name
                    )
                    written = 0
                    with open(tmp_path, "wb") as out_f:
                        async for chunk in resp.aiter_bytes(
                            chunk_size=SFTP_CHUNK_BYTES
                        ):
                            if not chunk:
                                continue
                            written += len(chunk)
                            if written > max_file_bytes:
                                return (
                                    False,
                                    0,
                                    acc,
                                    target,
                                    {
                                        "status": "error",
                                        "error_code": "file_too_large",
                                        "http_status": 413,
                                        "error": (
                                            "Fichier trop volumineux "
                                            f"(> {max_file_bytes} octets)."
                                        ),
                                    },
                                )
                            out_f.write(chunk)

                    os.replace(tmp_path, dest_abs)
                    tmp_path = None
                    completed = True
                    break
            except httpx.RequestError as exc:
                return (
                    False,
                    0,
                    acc,
                    target,
                    {
                        "status": "error",
                        "error_code": "worker_unreachable",
                        "http_status": 503,
                        "error": f"Service Client Worker injoignable : {exc}",
                    },
                )
            except Exception as exc:
                return (
                    False,
                    0,
                    acc,
                    target,
                    {
                        "status": "error",
                        "error_code": "worker_error",
                        "http_status": 500,
                        "error": f"Erreur téléchargement SFTP : {exc}",
                    },
                )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    if not completed:
        return (
            False,
            0,
            acc,
            target,
            {
                "status": "error",
                "error_code": "not_found",
                "http_status": 404,
                "error": "Session SFTP introuvable après reconnexion.",
            },
        )
    return True, written, acc, target, None


async def _stream_upload_single_file(
    client: httpx.AsyncClient,
    safe_uid: str,
    safe_cid: str,
    clean_acc: str,
    target_abs: str,
    safe_rel: str,
    final_remote: str,
    overwrite: bool = False,
    max_file_bytes: Optional[int] = None,
    lang: Optional[str] = None,
) -> tuple[bool, int, str, str, str, Optional[Dict[str, Any]]]:
    """Streame un fichier local Codex vers une cible distante SFTP."""
    acc = clean_acc
    target = ""

    for attempt in range(2):
        sftp_sid, acc, target, conn_err = await _ensure_sftp_session(
            safe_uid, safe_cid, clean_acc, lang=lang
        )
        if conn_err is not None or not sftp_sid:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                conn_err
                or {
                    "status": "error",
                    "error_code": "worker_error",
                    "http_status": 502,
                    "error": "Session SFTP indisponible.",
                },
            )

        try:
            fd, fst = _open_regular_file_ro(
                target_abs, follow_symlinks=False
            )
        except FileNotFoundError:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                {
                    "status": "error",
                    "error_code": "not_found",
                    "http_status": 404,
                    "error": f"Fichier local introuvable : '{safe_rel}'.",
                },
            )
        except ValueError as exc:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                {
                    "status": "error",
                    "error_code": "invalid_path",
                    "http_status": 400,
                    "error": str(exc),
                },
            )
        except OSError as exc:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                {
                    "status": "error",
                    "error_code": "io_error",
                    "http_status": 500,
                    "error": f"Erreur ouverture fichier local : {exc}",
                },
            )

        if max_file_bytes is not None and fst.st_size > max_file_bytes:
            try:
                os.close(fd)
            except OSError:
                pass
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                {
                    "status": "error",
                    "error_code": "file_too_large",
                    "http_status": 413,
                    "error": (
                        f"Fichier '{safe_rel}' trop volumineux "
                        f"(> {max_file_bytes} octets)."
                    ),
                },
            )

        try:
            async def _chunk_iter():
                while True:
                    chunk = await asyncio.to_thread(
                        os.read, fd, SFTP_CHUNK_BYTES
                    )
                    if not chunk:
                        break
                    yield chunk

            headers = {
                **_worker_headers(safe_uid, safe_cid),
                "Content-Type": "application/octet-stream",
                "Content-Length": str(fst.st_size),
            }
            params = {
                "path": final_remote,
                "overwrite": "true" if overwrite else "false",
            }
            up_url = (
                f"{ECHO_CLIENT_WORKER_BASE_URL}"
                f"/api/sftp/{sftp_sid}/upload"
            )
            response = await client.put(
                up_url,
                params=params,
                content=_chunk_iter(),
                headers=headers,
                timeout=SFTP_TRANSFER_TIMEOUT_SEC,
            )
        except httpx.RequestError as exc:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                {
                    "status": "error",
                    "error_code": "worker_unreachable",
                    "http_status": 503,
                    "error": f"Service Client Worker injoignable : {exc}",
                },
            )
        except Exception as exc:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                {
                    "status": "error",
                    "error_code": "worker_error",
                    "http_status": 500,
                    "error": f"Erreur téléversement SFTP : {exc}",
                },
            )
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

        if response.status_code == 404 and attempt == 0:
            try:
                err_body = response.json()
            except Exception:
                err_body = {}
            if (
                isinstance(err_body, dict)
                and err_body.get("error_code") == "not_found"
            ):
                continue

        if response.status_code != 200:
            return (
                False,
                0,
                acc,
                target,
                final_remote,
                _translate_worker_error(response),
            )

        resp_json = response.json()
        raw_size = (
            resp_json.get("size", fst.st_size)
            if isinstance(resp_json, dict)
            else fst.st_size
        )
        size_val = int(raw_size) if raw_size is not None else int(fst.st_size)
        return True, size_val, acc, target, final_remote, None

    return (
        False,
        0,
        acc,
        target,
        final_remote,
        {
            "status": "error",
            "error_code": "not_found",
            "http_status": 404,
            "error": "Session SFTP introuvable après reconnexion.",
        },
    )


async def _finalize_codex_sftp_import(
    safe_uid: str,
    safe_cid: str,
    ws: str,
    repo: CodexRepo,
    committed_rels: list[str],
    aec_target_rel: str,
    remote_path: str,
    commit_msg: str,
    total_bytes: int,
    acc: str,
    actor: str,
) -> tuple[Optional[str], Optional[str]]:
    """Exécute le commit Dulwich, le registre Codex et les événements AEC."""
    commit_hash: Optional[str] = None
    if (
        ws == "main"
        and repo.is_versioned
        and repo.repo is not None
        and committed_rels
    ):
        def _git_commit() -> str:
            porcelain.add(repo.repo_path, paths=committed_rels)
            sha = porcelain.commit(
                repo.repo_path,
                message=commit_msg.encode("utf-8"),
                author=b"ECHO SFTP <codex@echo.local>",
                committer=b"ECHO SFTP <codex@echo.local>",
            )
            return (
                sha.decode("ascii")
                if isinstance(sha, bytes)
                else str(sha)
            )

        commit_hash = await asyncio.to_thread(_git_commit)
        for rel in committed_rels:
            await sync_codex_registry_save(
                safe_uid,
                safe_cid,
                ws,
                rel,
                commit_hash,
                commit_msg,
                repo_base_dir=repo.repo_path,
            )

    state = EchoStateManager(user_id=safe_uid, chat_id=safe_cid)
    aec_event_id = await asyncio.to_thread(
        EchoAEC.record_resource_import_event,
        state,
        ws,
        aec_target_rel,
        source_label=f"SFTP ({acc})",
        remote_path=remote_path,
        size_bytes=total_bytes,
        actor=actor,
    )
    if ws == "main" and (actor or "agent").strip().lower() != "user":
        has_urn = await asyncio.to_thread(
            state.has_pending_directive, "codex_urn_directive"
        )
        if not has_urn:
            ws_list = " | ".join(
                f"'{k}'" for k in ECHO_CODEX_WORKSPACES.keys()
            )
            example_rel = committed_rels[0] if committed_rels else aec_target_rel
            directive_content = (
                "Le Modèle DOIT citer tout fichier Codex sous la forme "
                "stricte [libellé](codex:CHAT_SCOPE:WORKSPACE/"
                "CHEMIN_RELATIF) "
                f"(ex: [nom_fichier](codex:current:main/{example_rel})) "
                "avec CHAT_SCOPE ∈ {'current', chat_id} "
                f"et WORKSPACE ∈ {{{ws_list}}} (consulter "
                "tool_advisor('codex_management') pour le protocole)."
            )
            await asyncio.to_thread(
                EchoAEC.record_event,
                state_manager=state,
                event_name="codex_urn_directive",
                summary=directive_content,
                resource_type="aec_directive",
            )
    return commit_hash, aec_event_id


def _resolve_recursive_dir_target(
    raw_dst: str,
    src_name: str,
    *,
    dst_exists_as_dir: bool,
    resolved_existing_path: str = "",
) -> str:
    """Résout le chemin cible final d'un dossier transféré récursivement.

    Si la destination existe déjà en tant que répertoire (et qu'elle porte un
    nom différent du dossier source, ou qu'un slash final / '.' est fourni),
    le dossier source est placé en tant que sous-dossier de la destination.
    Sinon (même nom sans slash final, ou destination inexistante), la
    destination est utilisée telle quelle (mise à jour en place ou renommage).
    """
    raw_clean = (raw_dst or "").strip()
    if not raw_clean:
        return src_name
    trailing_slash = raw_clean.endswith("/")
    is_dot = raw_clean in (".", "./")
    dst_base = (resolved_existing_path or raw_clean).rstrip("/") or "/"
    if dst_exists_as_dir and (
        is_dot
        or trailing_slash
        or posixpath.basename(dst_base) != src_name
    ):
        return posixpath.join(dst_base, src_name)
    return dst_base


async def _sftp_download_directory_to_codex(
    safe_uid: str,
    safe_cid: str,
    clean_acc: str,
    ws: str,
    stat_res: Dict[str, Any],
    clean_remote: str,
    local_path: str,
    overwrite: bool,
    actor: str,
    sub_sid: str,
    lang: Optional[str],
    group_id: str = "",
) -> Dict[str, Any]:
    """Télécharge récursivement un répertoire distant SFTP vers Codex."""
    max_files, max_file_bytes, max_total_bytes = _get_sftp_workspace_limits(ws)
    resolved_remote = str(stat_res.get("path") or clean_remote)
    src_dir_name = posixpath.basename(resolved_remote.rstrip("/"))
    raw_local = (local_path or "").strip()
    rel_root = raw_local or src_dir_name
    if not src_dir_name or not rel_root or rel_root in (".", ".."):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Impossible de déduire un répertoire local cible.",
        }

    queue: list[tuple[str, str]] = [(resolved_remote, "")]
    rel_dirs: list[str] = [""]
    files_to_download: list[tuple[str, str, int]] = []
    skipped_symlinks = 0
    total_expected = 0
    acc = str(stat_res.get("account_id") or clean_acc)
    target = str(stat_res.get("target") or "")

    while queue:
        curr_dir, curr_rel = queue.pop(0)
        list_res = await sftp_list(
            safe_uid,
            safe_cid,
            clean_acc,
            remote_path=curr_dir,
            actor=actor,
            lang=lang,
        )
        if list_res.get("status") == "error":
            return list_res
        if list_res.get("account_id"):
            acc = str(list_res["account_id"])
        if list_res.get("target"):
            target = str(list_res["target"])
        if list_res.get("truncated"):
            return {
                "status": "error",
                "error_code": "too_many_files",
                "http_status": 413,
                "error": (
                    f"Répertoire trop volumineux (> {SFTP_LIST_MAX_ENTRIES} "
                    "entrées dans un dossier)."
                ),
            }
        for entry in list_res.get("entries") or []:
            if entry.get("is_link"):
                skipped_symlinks += 1
                continue
            name = str(entry.get("name") or "").strip()
            if name in ("", ".", ".."):
                continue
            child_remote = str(
                entry.get("path")
                or posixpath.join(curr_dir.rstrip("/") or "/", name)
            )
            child_rel = f"{curr_rel}/{name}" if curr_rel else name
            if entry.get("is_dir"):
                rel_dirs.append(child_rel)
                queue.append((child_remote, child_rel))
                continue
            fsize = int(entry.get("size") or 0)
            if fsize > max_file_bytes:
                return {
                    "status": "error",
                    "error_code": "file_too_large",
                    "http_status": 413,
                    "error": (
                        f"Fichier '{child_rel}' trop volumineux "
                        f"(> {max_file_bytes} octets)."
                    ),
                }
            total_expected += fsize
            if total_expected > max_total_bytes:
                return {
                    "status": "error",
                    "error_code": "file_too_large",
                    "http_status": 413,
                    "error": (
                        "Taille totale du transfert trop volumineuse "
                        f"(> {max_total_bytes} octets)."
                    ),
                }
            files_to_download.append((child_remote, child_rel, fsize))
            if len(files_to_download) > max_files:
                return {
                    "status": "error",
                    "error_code": "too_many_files",
                    "http_status": 413,
                    "error": (
                        "Trop de fichiers dans le transfert récursif "
                        f"(> {max_files})."
                    ),
                }

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(safe_uid, safe_cid, workspace=ws)
        scoped_root = rel_root
        try:
            if ws == "sandbox" and sub_sid:
                known_sids = _load_known_sub_sids_for_sftp_write(
                    safe_uid, safe_cid, rel_root, sub_sid, group_id
                )
                scoped_root = scope_subagent_sandbox_path(
                    rel_root,
                    sub_sid=sub_sid,
                    sandbox_root=repo.repo_path,
                    for_write=True,
                    group_id=group_id,
                    known_sub_sids=known_sids,
                )
            safe_root = repo._secure_path(scoped_root, allow_empty=False)
            root_abs = os.path.join(repo.repo_path, *safe_root.split("/"))
            if (
                raw_local
                and os.path.lexists(root_abs)
                and not os.path.islink(root_abs)
                and os.path.isdir(root_abs)
                and (
                    raw_local.endswith("/")
                    or posixpath.basename(safe_root.rstrip("/"))
                    != src_dir_name
                )
            ):
                safe_root = repo._secure_path(
                    f"{safe_root}/{src_dir_name}", allow_empty=False
                )
                root_abs = os.path.join(repo.repo_path, *safe_root.split("/"))
            dirs_to_create: list[tuple[str, str]] = []
            for d_rel in rel_dirs:
                d_safe = (
                    safe_root
                    if not d_rel
                    else repo._secure_path(
                        f"{safe_root}/{d_rel}", allow_empty=False
                    )
                )
                d_abs = os.path.join(repo.repo_path, *d_safe.split("/"))
                dirs_to_create.append((d_safe, d_abs))

            resolved_files: list[tuple[str, str, str]] = []
            for f_remote, f_rel, _ in files_to_download:
                safe_file_rel = repo._secure_path(
                    f"{safe_root}/{f_rel}", allow_empty=False
                )
                file_abs = os.path.join(
                    repo.repo_path, *safe_file_rel.split("/")
                )
                resolved_files.append((f_remote, safe_file_rel, file_abs))
        except CodexPathConflictError as exc:
            return {
                "status": "error",
                "error_code": "path_conflict",
                "http_status": 409,
                "error": str(exc),
            }
        except ValueError as exc:
            return {
                "status": "error",
                "error_code": "invalid_path",
                "http_status": 400,
                "error": str(exc),
            }

        # Vérification des ancêtres de root_abs avant toute création sur disque
        repo_abs = os.path.abspath(repo.repo_path)
        rel_anc = os.path.relpath(os.path.abspath(root_abs), repo_abs)
        cur_anc = repo_abs
        for seg in rel_anc.split(os.sep):
            if not seg or seg == ".":
                continue
            cur_anc = os.path.join(cur_anc, seg)
            if os.path.lexists(cur_anc) and (
                os.path.islink(cur_anc) or not os.path.isdir(cur_anc)
            ):
                return {
                    "status": "error",
                    "error_code": "path_conflict",
                    "http_status": 409,
                    "error": (
                        f"Conflit de chemin : '{seg}' est un fichier "
                        "ou lien symbolique."
                    ),
                }

        for d_safe, d_abs in dirs_to_create:
            if os.path.lexists(d_abs) and (
                os.path.islink(d_abs) or not os.path.isdir(d_abs)
            ):
                return {
                    "status": "error",
                    "error_code": "path_conflict",
                    "http_status": 409,
                    "error": (
                        f"Conflit de chemin : '{d_safe}' est un fichier "
                        "ou lien symbolique."
                    ),
                }

        for _, safe_file_rel, file_abs in resolved_files:
            if os.path.lexists(file_abs):
                if os.path.islink(file_abs) or os.path.isdir(file_abs):
                    return {
                        "status": "error",
                        "error_code": "path_conflict",
                        "http_status": 409,
                        "error": (
                            f"Conflit de chemin : '{safe_file_rel}' est un "
                            "dossier ou lien symbolique."
                        ),
                    }
                if not overwrite:
                    return {
                        "status": "error",
                        "error_code": "file_already_exists",
                        "http_status": 409,
                        "error": (
                            f"Le fichier '{safe_file_rel}' existe déjà dans "
                            f"{ws}. Utiliser overwrite=True pour le remplacer."
                        ),
                    }

        try:
            for _, d_abs in dirs_to_create:
                repo._ensure_parent_dirs_safe(d_abs)
                os.makedirs(d_abs, exist_ok=True)
        except CodexPathConflictError as exc:
            return {
                "status": "error",
                "error_code": "path_conflict",
                "http_status": 409,
                "error": str(exc),
            }
        except ValueError as exc:
            return {
                "status": "error",
                "error_code": "invalid_path",
                "http_status": 400,
                "error": str(exc),
            }

        client = get_internal_http_client()
        total_written = 0
        downloaded_rels: list[str] = []
        for f_remote, safe_file_rel, file_abs in resolved_files:
            remaining = max(0, max_total_bytes - total_written)
            ok, written, dl_acc, dl_target, err = (
                await _stream_download_single_file(
                    client,
                    safe_uid,
                    safe_cid,
                    clean_acc,
                    f_remote,
                    file_abs,
                    min(max_file_bytes, remaining),
                    lang=lang,
                )
            )
            if dl_acc:
                acc = dl_acc
            if dl_target:
                target = dl_target
            if not ok:
                return err or {
                    "status": "error",
                    "error_code": "worker_error",
                    "http_status": 500,
                    "error": "Erreur téléchargement SFTP.",
                }
            total_written += written
            downloaded_rels.append(safe_file_rel)

        commit_msg = (
            f"SFTP import dir ({acc}): {resolved_remote} -> {safe_root} "
            f"({len(downloaded_rels)} files)"
        )
        commit_hash, aec_event_id = await _finalize_codex_sftp_import(
            safe_uid=safe_uid,
            safe_cid=safe_cid,
            ws=ws,
            repo=repo,
            committed_rels=downloaded_rels,
            aec_target_rel=safe_root,
            remote_path=resolved_remote,
            commit_msg=commit_msg,
            total_bytes=total_written,
            acc=acc,
            actor=actor,
        )

        return {
            "status": "success",
            "recursive": True,
            "is_dir": True,
            "account_id": acc,
            "target": target or stat_res.get("target") or "",
            "remote_path": resolved_remote,
            "workspace": ws,
            "local_path": safe_root,
            "files_count": len(downloaded_rels),
            "dirs_count": len(rel_dirs),
            "size_bytes": total_written,
            "skipped_symlinks": skipped_symlinks,
            "files": downloaded_rels[:50],
            "commit_hash": commit_hash,
            "aec_event_id": aec_event_id,
        }


async def sftp_download_to_codex(
    user_id: str,
    chat_id: str,
    account_id: str,
    remote_path: str,
    workspace: str = "sandbox",
    local_path: str = "",
    overwrite: bool = False,
    recursive: bool = False,
    actor: str = "agent",
    sub_sid: str = "",
    lang: Optional[str] = None,
    group_id: str = "",
) -> Dict[str, Any]:
    """Télécharge un fichier ou répertoire distant SFTP vers Codex."""
    safe_uid, safe_cid, clean_acc, ctx_err = _validate_ctx_and_account(
        user_id, chat_id, account_id
    )
    if ctx_err is not None:
        return ctx_err

    clean_remote = (remote_path or "").strip()
    if not clean_remote:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Le paramètre 'remote_path' est obligatoire.",
        }

    ws = (workspace or "sandbox").strip().lower()
    if not is_codex_workspace_generic_writable(ws):
        return {
            "status": "error",
            "error_code": "invalid_workspace",
            "http_status": 400,
            "error": (
                f"❌ Workspace cible non autorisé pour l'import SFTP : '{ws}'."
            ),
        }

    denied = await asyncio.to_thread(
        check_remote_permission_sync,
        safe_uid,
        safe_cid,
        "sftp_ro",
        actor=actor,
        session_id="",
        name=clean_acc,
    )
    if denied is not None:
        return denied

    if recursive:
        stat_res = await sftp_stat(
            safe_uid,
            safe_cid,
            clean_acc,
            remote_path=clean_remote,
            actor=actor,
            lang=lang,
        )
        if stat_res.get("status") == "error":
            return stat_res
        if bool(stat_res.get("is_dir")):
            return await _sftp_download_directory_to_codex(
                safe_uid=safe_uid,
                safe_cid=safe_cid,
                clean_acc=clean_acc,
                ws=ws,
                stat_res=stat_res,
                clean_remote=clean_remote,
                local_path=local_path,
                overwrite=overwrite,
                actor=actor,
                sub_sid=sub_sid,
                lang=lang,
                group_id=group_id,
            )

    rel_path = (local_path or "").strip() or posixpath.basename(
        clean_remote.rstrip("/")
    )
    if not rel_path:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Impossible de déduire un chemin local cible.",
        }

    _, max_bytes, _ = _get_sftp_workspace_limits(ws)

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(safe_uid, safe_cid, workspace=ws)
        try:
            if ws == "sandbox" and sub_sid:
                known_sids = _load_known_sub_sids_for_sftp_write(
                    safe_uid, safe_cid, rel_path, sub_sid, group_id
                )
                rel_path = scope_subagent_sandbox_path(
                    rel_path,
                    sub_sid=sub_sid,
                    sandbox_root=repo.repo_path,
                    for_write=True,
                    group_id=group_id,
                    known_sub_sids=known_sids,
                )
            safe_rel = repo._secure_path(rel_path, allow_empty=False)
            target_abs = os.path.join(repo.repo_path, *safe_rel.split("/"))
            repo._ensure_parent_dirs_safe(target_abs)
        except CodexPathConflictError as exc:
            return {
                "status": "error",
                "error_code": "path_conflict",
                "http_status": 409,
                "error": str(exc),
            }
        except ValueError as exc:
            return {
                "status": "error",
                "error_code": "invalid_path",
                "http_status": 400,
                "error": str(exc),
            }

        if os.path.lexists(target_abs):
            if os.path.islink(target_abs) or os.path.isdir(target_abs):
                return {
                    "status": "error",
                    "error_code": "path_conflict",
                    "http_status": 409,
                    "error": (
                        f"Conflit de chemin : '{safe_rel}' est un dossier "
                        "ou lien symbolique."
                    ),
                }
            if not overwrite:
                return {
                    "status": "error",
                    "error_code": "file_already_exists",
                    "http_status": 409,
                    "error": (
                        f"Le fichier '{safe_rel}' existe déjà dans {ws}. "
                        "Utiliser overwrite=True pour le remplacer."
                    ),
                }

        client = get_internal_http_client()
        ok, written, acc, target, err = await _stream_download_single_file(
            client,
            safe_uid,
            safe_cid,
            clean_acc,
            clean_remote,
            target_abs,
            max_bytes,
            lang=lang,
        )
        if not ok:
            return err or {
                "status": "error",
                "error_code": "worker_error",
                "http_status": 500,
                "error": "Erreur téléchargement SFTP.",
            }

        commit_msg = f"SFTP import ({acc}): {clean_remote} -> {safe_rel}"
        commit_hash, aec_event_id = await _finalize_codex_sftp_import(
            safe_uid=safe_uid,
            safe_cid=safe_cid,
            ws=ws,
            repo=repo,
            committed_rels=[safe_rel],
            aec_target_rel=safe_rel,
            remote_path=clean_remote,
            commit_msg=commit_msg,
            total_bytes=written,
            acc=acc,
            actor=actor,
        )

        return {
            "status": "success",
            "account_id": acc,
            "target": target,
            "remote_path": clean_remote,
            "workspace": ws,
            "local_path": safe_rel,
            "size_bytes": written,
            "commit_hash": commit_hash,
            "aec_event_id": aec_event_id,
        }


async def _sftp_upload_directory_from_codex(
    safe_uid: str,
    safe_cid: str,
    clean_acc: str,
    ws: str,
    safe_rel: str,
    target_abs: str,
    remote_path: str,
    overwrite: bool,
    actor: str,
    lang: Optional[str],
) -> Dict[str, Any]:
    """Téléverse récursivement un répertoire Codex vers une cible SFTP."""
    src_dir_name = posixpath.basename(safe_rel.rstrip("/"))
    if not src_dir_name:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Chemin source Codex invalide.",
        }

    max_files, max_file_bytes, max_total_bytes = _get_sftp_workspace_limits(ws)
    rel_dirs: list[str] = []
    local_files: list[tuple[str, str]] = []
    skipped_symlinks = 0
    total_expected = 0

    for dirpath, dirnames, filenames in os.walk(
        target_abs, followlinks=False
    ):
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname == ".git":
                continue
            d_abs = os.path.join(dirpath, dname)
            if os.path.islink(d_abs):
                skipped_symlinks += 1
                continue
            kept_dirs.append(dname)
            rel_sub = os.path.relpath(d_abs, target_abs).replace("\\", "/")
            if rel_sub and rel_sub != ".":
                rel_dirs.append(rel_sub)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            f_abs = os.path.join(dirpath, fname)
            if os.path.islink(f_abs):
                skipped_symlinks += 1
                continue
            f_rel = os.path.relpath(f_abs, target_abs).replace("\\", "/")
            fsize = os.lstat(f_abs).st_size
            if fsize > max_file_bytes:
                return {
                    "status": "error",
                    "error_code": "file_too_large",
                    "http_status": 413,
                    "error": (
                        f"Fichier '{f_rel}' trop volumineux "
                        f"(> {max_file_bytes} octets)."
                    ),
                }
            total_expected += fsize
            if total_expected > max_total_bytes:
                return {
                    "status": "error",
                    "error_code": "file_too_large",
                    "http_status": 413,
                    "error": (
                        "Taille totale du transfert trop volumineuse "
                        f"(> {max_total_bytes} octets)."
                    ),
                }
            local_files.append((f_abs, f_rel))
            if len(local_files) > max_files:
                return {
                    "status": "error",
                    "error_code": "too_many_files",
                    "http_status": 413,
                    "error": (
                        "Trop de fichiers dans le transfert récursif "
                        f"(> {max_files})."
                    ),
                }

    raw_remote = (remote_path or "").strip()
    if raw_remote:
        probe_path = raw_remote if raw_remote in (".", "/") else (raw_remote.rstrip("/") or "/")
        stat_dst = await _call_sftp_json_op(
            safe_uid,
            safe_cid,
            clean_acc,
            "stat",
            {"path": probe_path},
            permission_key="sftp_rw",
            actor=actor,
            lang=lang,
        )
        if stat_dst.get("status") == "success":
            if not bool(stat_dst.get("is_dir")):
                return {
                    "status": "error",
                    "error_code": "path_conflict",
                    "http_status": 409,
                    "error": (
                        f"Conflit de chemin : '{probe_path}' existe déjà et "
                        "n'est pas un répertoire."
                    ),
                }
            final_remote_root = _resolve_recursive_dir_target(
                raw_remote,
                src_dir_name,
                dst_exists_as_dir=True,
                resolved_existing_path=str(stat_dst.get("path") or probe_path),
            )
        elif stat_dst.get("error_code") == "sftp_not_found":
            final_remote_root = _resolve_recursive_dir_target(
                raw_remote,
                src_dir_name,
                dst_exists_as_dir=False,
            )
        else:
            return stat_dst
    else:
        final_remote_root = src_dir_name

    if not final_remote_root:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Chemin distant SFTP requis.",
        }

    files_to_upload = [
        (f_abs, f_rel, posixpath.join(final_remote_root, f_rel))
        for f_abs, f_rel in local_files
    ]

    mk_root = await sftp_mkdir(
        safe_uid,
        safe_cid,
        clean_acc,
        remote_path=final_remote_root,
        parents=True,
        actor=actor,
        lang=lang,
    )
    if mk_root.get("status") == "error":
        return mk_root
    acc = str(mk_root.get("account_id") or clean_acc)
    target = str(mk_root.get("target") or "")

    for d_rel in rel_dirs:
        mk_sub = await sftp_mkdir(
            safe_uid,
            safe_cid,
            clean_acc,
            remote_path=posixpath.join(final_remote_root, d_rel),
            parents=True,
            actor=actor,
            lang=lang,
        )
        if mk_sub.get("status") == "error":
            return mk_sub

    client = get_internal_http_client()
    total_sent = 0
    uploaded_rels: list[str] = []
    for f_abs, f_rel, remote_f in files_to_upload:
        ok, sent_bytes, up_acc, up_target, _, err = (
            await _stream_upload_single_file(
                client,
                safe_uid,
                safe_cid,
                clean_acc,
                f_abs,
                f_rel,
                remote_f,
                overwrite=overwrite,
                max_file_bytes=max_file_bytes,
                lang=lang,
            )
        )
        if up_acc:
            acc = up_acc
        if up_target:
            target = up_target
        if not ok:
            return err or {
                "status": "error",
                "error_code": "worker_error",
                "http_status": 500,
                "error": "Erreur téléversement SFTP.",
            }
        total_sent += sent_bytes
        uploaded_rels.append(f_rel)

    return {
        "status": "success",
        "recursive": True,
        "is_dir": True,
        "account_id": acc,
        "target": target,
        "workspace": ws,
        "local_path": safe_rel,
        "remote_path": final_remote_root,
        "files_count": len(uploaded_rels),
        "dirs_count": 1 + len(rel_dirs),
        "size_bytes": total_sent,
        "skipped_symlinks": skipped_symlinks,
        "files": uploaded_rels[:50],
    }


async def sftp_upload_from_codex(
    user_id: str,
    chat_id: str,
    account_id: str,
    workspace: str,
    local_path: str,
    remote_path: str = "",
    overwrite: bool = False,
    recursive: bool = False,
    actor: str = "agent",
    sub_sid: str = "",
    lang: Optional[str] = None,
    group_id: str = "",
) -> Dict[str, Any]:
    """Téléverse un fichier ou répertoire Codex vers une cible SFTP."""
    safe_uid, safe_cid, clean_acc, ctx_err = _validate_ctx_and_account(
        user_id, chat_id, account_id
    )
    if ctx_err is not None:
        return ctx_err

    ws = (workspace or "sandbox").strip().lower()
    if not is_codex_workspace_generic_writable(ws):
        return {
            "status": "error",
            "error_code": "invalid_workspace",
            "http_status": 400,
            "error": (
                "❌ Workspace source non autorisé pour l'export SFTP : "
                f"'{ws}'."
            ),
        }

    clean_local = (local_path or "").strip()
    if not clean_local:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Le paramètre 'local_path' est obligatoire.",
        }

    denied = await asyncio.to_thread(
        check_remote_permission_sync,
        safe_uid,
        safe_cid,
        "sftp_rw",
        actor=actor,
        session_id="",
        name=clean_acc,
    )
    if denied is not None:
        return denied

    repo = CodexRepo(safe_uid, safe_cid, workspace=ws)
    rel_path = clean_local
    if ws == "sandbox" and sub_sid:
        rel_path = scope_subagent_sandbox_path(
            rel_path,
            sub_sid=sub_sid,
            sandbox_root=repo.repo_path,
            for_write=False,
            allow_existing=True,
            group_id=group_id,
        )
    try:
        safe_rel = repo._secure_path(rel_path, allow_empty=False)
        target_abs = os.path.join(repo.repo_path, *safe_rel.split("/"))
    except (CodexPathConflictError, ValueError) as exc:
        return {
            "status": "error",
            "error_code": "invalid_path",
            "http_status": 400,
            "error": str(exc),
        }

    if (
        os.path.lexists(target_abs)
        and not os.path.islink(target_abs)
        and os.path.isdir(target_abs)
    ):
        if not recursive:
            return {
                "status": "error",
                "error_code": "sftp_is_directory",
                "http_status": 409,
                "error": (
                    "Impossible de téléverser un répertoire sans "
                    "recursive=True."
                ),
            }
        return await _sftp_upload_directory_from_codex(
            safe_uid=safe_uid,
            safe_cid=safe_cid,
            clean_acc=clean_acc,
            ws=ws,
            safe_rel=safe_rel,
            target_abs=target_abs,
            remote_path=remote_path,
            overwrite=overwrite,
            actor=actor,
            lang=lang,
        )

    final_remote = (remote_path or "").strip() or posixpath.basename(safe_rel)
    if not final_remote:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "http_status": 400,
            "error": "❌ Chemin distant SFTP requis.",
        }

    _, max_file_bytes, _ = _get_sftp_workspace_limits(ws)
    client = get_internal_http_client()
    ok, size_val, acc, target, remote_final, err = (
        await _stream_upload_single_file(
            client,
            safe_uid,
            safe_cid,
            clean_acc,
            target_abs,
            safe_rel,
            final_remote,
            overwrite=overwrite,
            max_file_bytes=max_file_bytes,
            lang=lang,
        )
    )
    if not ok:
        return err or {
            "status": "error",
            "error_code": "worker_error",
            "http_status": 500,
            "error": "Erreur téléversement SFTP.",
        }

    return {
        "status": "success",
        "account_id": acc,
        "target": target,
        "workspace": ws,
        "local_path": safe_rel,
        "remote_path": remote_final,
        "size_bytes": size_val,
    }
