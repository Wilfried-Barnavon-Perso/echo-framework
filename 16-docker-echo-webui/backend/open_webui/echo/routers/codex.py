# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Codex Router
author: Wilfried BARNAVON
version: 6.29.1.1
description: Routeur FastAPI pour dépôts Codex et conteneurs de session (/echo/v1/codex).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.29.1.1: Contrôle d'accès multi-membres des Canaux ECHO via resolve_authorized_chat_owner (read, write, require_owner sur /{chat_id}/chats et /ai-edit).  # noqa: E501
# 6.26.13.1: Ajout des endpoints d'export ZIP streaming à la volée POST /{chat_id}/export-ticket (tickets jetables 60s) et GET /export/{ticket} (StreamingResponse application/zip, anti-buffering, usage unique).  # noqa: E501
# 6.26.11.1: Support du paramètre optionnel commit sur GET /{chat_id}/download pour téléchargement et aperçu binaire historique, avec mutualisation _resolve_download_media_type.  # noqa: E501
# 6.26.10.1: Ouverture DELETE /{chat_id}/file aux 5 domaines (is_codex_domain_user_deletable), garde plans 409 si executing, détachement files + Chats.detach_files_from_chat et EchoAEC.record_resource_removal_event.  # noqa: E501
# 6.18.18.1: Résolution MIME IANA explicite + X-Content-Type-Options: nosniff dans GET /{chat_id}/download (fix aperçu PDF et médias, défense XSS sur HTML/SVG).

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import posixpath
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from pydantic import BaseModel

from open_webui.echo.http_utils import resolve_authorized_chat_owner
from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.echo.storage import EchoStorageProvider
from open_webui.models.chats import Chats, is_channel_chat
from open_webui.utils.auth import get_verified_user

ensure_echo_sys_path()
try:
    from echo_aec import EchoAEC  # type: ignore
    from echo_codex_git import (  # type: ignore
        CodexDirectoryNotEmptyError,
        CodexPathConflictError,
        CodexRepo,
        collect_codex_export_entries,
        iter_codex_zip_stream,
        resolve_codex_export_root,
        sync_codex_registry_delete,
        sync_codex_registry_relocate,
        sync_codex_registry_save,
    )
    from echo_constants import (  # type: ignore
        CODEX_EXPORT_MAX_ACTIVE_TICKETS,
        CODEX_EXPORT_TICKET_TTL_SEC,
        CODEX_FILES_DOMAIN_NAME,
        CODEX_QUICK_ACTIONS,
        CODEX_WORKSPACE_GENERATED,
        CODEX_WORKSPACE_MAIN,
        CODEX_WORKSPACE_PLANS,
        CODEX_WORKSPACE_SANDBOX,
        ECHO_CODEX_EDIT_TIMEOUT,
        ECHO_CODEX_WORKSPACES,
        ECHO_MODELS_REGISTRY,
        get_generation_config,
        is_codex_domain_user_deletable,
        is_codex_workspace_exportable,
        is_codex_workspace_generic_writable,
        is_codex_workspace_versioned,
    )
    from echo_gemini_client import EchoGeminiClient  # type: ignore
    from echo_paths import (  # type: ignore
        get_codex_lock,
        get_echo_global_path,
        get_echo_session_path,
        resolve_confined_codex_path,
        sanitize_echo_id,
    )
    from echo_prompts import SYS_CODEX_EDIT  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_aec import EchoAEC  # type: ignore
    from echo_codex_git import (  # type: ignore
        CodexDirectoryNotEmptyError,
        CodexPathConflictError,
        CodexRepo,
        collect_codex_export_entries,
        iter_codex_zip_stream,
        resolve_codex_export_root,
        sync_codex_registry_delete,
        sync_codex_registry_relocate,
        sync_codex_registry_save,
    )
    from echo_constants import (  # type: ignore
        CODEX_EXPORT_MAX_ACTIVE_TICKETS,
        CODEX_EXPORT_TICKET_TTL_SEC,
        CODEX_FILES_DOMAIN_NAME,
        CODEX_QUICK_ACTIONS,
        CODEX_WORKSPACE_GENERATED,
        CODEX_WORKSPACE_MAIN,
        CODEX_WORKSPACE_PLANS,
        CODEX_WORKSPACE_SANDBOX,
        ECHO_CODEX_EDIT_TIMEOUT,
        ECHO_CODEX_WORKSPACES,
        ECHO_MODELS_REGISTRY,
        get_generation_config,
        is_codex_domain_user_deletable,
        is_codex_workspace_exportable,
        is_codex_workspace_generic_writable,
        is_codex_workspace_versioned,
    )
    from echo_gemini_client import EchoGeminiClient  # type: ignore
    from echo_paths import (  # type: ignore
        get_codex_lock,
        get_echo_global_path,
        get_echo_session_path,
        resolve_confined_codex_path,
        sanitize_echo_id,
    )
    from echo_prompts import SYS_CODEX_EDIT  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore

log = logging.getLogger(__name__)

router = APIRouter()

_PLAN_FRONTMATTER_RE = re.compile(r"^(---\r?\n)(.*?)(\r?\n---(?:\r?\n|$))", re.DOTALL)
_PLAN_STATUS_RE = re.compile(r"^status:\s*['\"]?([a-zA-Z0-9_-]+)['\"]?\s*$", re.MULTILINE)
_PLAN_ID_RE = re.compile(r"^plan_id:\s*['\"]?([a-zA-Z0-9_-]+)['\"]?\s*$", re.MULTILINE)


def _safe_record_removal_aec(
    safe_uid: str,
    safe_cid: str,
    resource_type: Optional[str],
    target_name: str,
    *,
    resource_id: Optional[str] = None,
    workspace: Optional[str] = None,
    reverted_to_vault: bool = False,
) -> None:
    """Enregistre de façon non bloquante un événement AEC de suppression/détachement Codex UI."""
    try:
        sm = EchoStateManager(user_id=safe_uid, chat_id=safe_cid)
        EchoAEC.record_resource_removal_event(
            sm,
            resource_type,
            target_name,
            resource_id=resource_id,
            workspace=workspace,
            reverted_to_vault=reverted_to_vault,
        )
    except Exception as exc:
        log.warning("AEC resource_removal ignoré (%s/%s): %s", resource_type, target_name, exc)


class FileSavePayload(BaseModel):
    path: str
    content: str
    workspace: str = "main"
    message: Optional[str] = None


class MkdirPayload(BaseModel):
    workspace: str = "main"
    path: str


class RenamePayload(BaseModel):
    workspace: str = "main"
    old_path: str
    new_path: str


class RestorePayload(BaseModel):
    workspace: str = "main"
    path: str
    commit_hash: str


class AiEditPayload(BaseModel):
    workspace: str = "main"
    path: str
    instruction: str = ""
    quick_action: Optional[str] = None
    content: str
    selection: Optional[str] = None
    language: Optional[str] = None
    model: str = "MODEL_APOLLO"


_ALLOWED_AI_EDIT_MODELS = ("MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA", "MODEL_ZEPHYR")

_CODEX_FALLBACK_MIME_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".weba": "audio/webm",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mov": "video/quicktime",
}
_UNSAFE_INLINE_MIMES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
})


def _format_hex_preview(raw_bytes: bytes, limit: int = 4096) -> str:
    """Formate un aperçu hexadécimal (16 octets par ligne + colonne ASCII)."""
    chunk = raw_bytes[:limit]
    lines = []
    for offset in range(0, len(chunk), 16):
        row = chunk[offset:offset + 16]
        hex_left = " ".join(f"{b:02x}" for b in row[:8])
        hex_right = " ".join(f"{b:02x}" for b in row[8:])
        hex_part = f"{hex_left:<23}  {hex_right:<23}".rstrip()
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        lines.append(f"{offset:08x}  {hex_part:<48}  |{ascii_part}|")
    if len(raw_bytes) > limit:
        lines.append(f"... ({len(raw_bytes) - limit} octets supplémentaires tronqués)")
    return "\n".join(lines)


def _resolve_safe_files_path(
    safe_uid: str,
    files_dir: str,
    rel_path: str,
    allow_empty: bool = False,
) -> str:
    """Résout et confine un chemin dans 'files' (autorisant uniquement les symlinks Vault de l'utilisateur)."""
    glob_files = get_echo_global_path(safe_uid, "files")
    try:
        _, abs_target = resolve_confined_codex_path(
            files_dir,
            rel_path or "",
            allow_empty=allow_empty,
            allowed_symlink_roots=(files_dir, glob_files),
        )
        return abs_target
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _list_files_entries_sync(
    files_dir: str,
    target_dir: str,
    safe_uid: str = "",
) -> list[dict]:
    """Liste de manière synchrone les entrées du conteneur 'files' pour asyncio.to_thread."""
    entries: list[dict] = []
    if not os.path.isdir(target_dir):
        return entries

    raw_roots = [files_dir]
    if safe_uid:
        raw_roots.append(get_echo_global_path(safe_uid, "files"))
    allowed_roots = tuple(os.path.realpath(r) for r in raw_roots if r)

    def _is_in_roots(real_p: str) -> bool:
        for root_r in allowed_roots:
            try:
                if os.path.commonpath([root_r, real_p]) == root_r:
                    return True
            except ValueError:
                continue
        return False

    def _sort_key(e: os.DirEntry) -> tuple[bool, str]:
        try:
            return (not e.is_dir(), e.name.lower())
        except OSError:
            return (True, e.name.lower())

    for item in sorted(os.scandir(target_dir), key=_sort_key):
        if item.is_symlink() and not _is_in_roots(os.path.realpath(item.path)):
            continue
        try:
            is_dir = item.is_dir()
            st = item.stat()
        except OSError:
            continue
        rel_item_path = os.path.relpath(item.path, files_dir).replace("\\", "/")
        mime, _ = mimetypes.guess_type(item.name)
        entries.append({
            "name": item.name,
            "path": rel_item_path,
            "filename": rel_item_path,
            "type": "directory" if is_dir else "file",
            "lang": "folder" if is_dir else CodexRepo.detect_language(item.name),
            "size": st.st_size if not is_dir else 0,
            "mime": mime or "application/octet-stream",
            "updated_at": int(st.st_mtime),
        })
    return entries


def _read_files_entry_sync(target_file: str, path: str) -> dict:
    """Lit un fichier du conteneur 'files' avec fallback aperçu hexadécimal."""
    st = os.stat(target_file)
    mime, _ = mimetypes.guess_type(target_file)
    mime_type = mime or "application/octet-stream"
    is_binary = False
    content = ""
    hex_preview = None
    try:
        with open(target_file, "r", encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        is_binary = True
        with open(target_file, "rb") as f:
            raw_bytes = f.read(4096)
        hex_preview = _format_hex_preview(raw_bytes)

    payload_res = {
        "path": path,
        "content": content if not is_binary else None,
        "is_binary": is_binary,
        "mime": mime_type,
        "mime_type": mime_type,
        "size_bytes": st.st_size,
        "total_lines": len(content.splitlines()) if not is_binary else 0,
        "language": CodexRepo.detect_language(path, None if is_binary else content),
    }
    if hex_preview is not None:
        payload_res["hex_preview"] = hex_preview
    return payload_res


def _list_repo_dir_sync(safe_uid: str, safe_cid: str, ws: str, path: str) -> list:
    repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
    return repo.list_directory(path)


def _read_repo_file_sync(
    safe_uid: str, safe_cid: str, ws: str, path: str, commit: Optional[str]
) -> Optional[dict]:
    repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
    if commit:
        return repo.read_file_at_commit(path, commit)
    return repo.read_file(path)


_EXPORT_TICKETS_LOCK = threading.Lock()
_EXPORT_TICKETS: dict[str, dict] = {}


def _purge_expired_export_tickets_locked(now: float) -> None:
    """Purge les tickets d'export expirés (appelant détenteur du verrou)."""
    expired = [
        key for key, item in _EXPORT_TICKETS.items()
        if item["expires_at"] < now
    ]
    for key in expired:
        _EXPORT_TICKETS.pop(key, None)


def _issue_export_ticket(
    safe_uid: str,
    safe_cid: str,
    ws: str,
) -> tuple[str, str]:
    """Émet un ticket éphémère à usage unique pour l'export ZIP Codex."""
    now = time.monotonic()
    filename = f"{ws}_{safe_cid}.zip"
    with _EXPORT_TICKETS_LOCK:
        _purge_expired_export_tickets_locked(now)
        while len(_EXPORT_TICKETS) >= CODEX_EXPORT_MAX_ACTIVE_TICKETS:
            oldest_key = next(iter(_EXPORT_TICKETS))
            _EXPORT_TICKETS.pop(oldest_key, None)
        ticket = secrets.token_urlsafe(32)
        _EXPORT_TICKETS[ticket] = {
            "user_id": safe_uid,
            "chat_id": safe_cid,
            "workspace": ws,
            "filename": filename,
            "expires_at": now + CODEX_EXPORT_TICKET_TTL_SEC,
        }
    return (ticket, filename)


def _consume_export_ticket(ticket: str) -> Optional[dict]:
    """Consomme atomiquement un ticket d'export s'il est valide."""
    if not ticket:
        return None
    now = time.monotonic()
    with _EXPORT_TICKETS_LOCK:
        _purge_expired_export_tickets_locked(now)
        entry = _EXPORT_TICKETS.pop(ticket, None)
    if entry and entry["expires_at"] >= now:
        return entry
    return None


def _has_exportable_files_sync(root_dir: str) -> bool:
    """Vérifie qu'au moins un fichier régulier exportable existe."""
    return os.path.isdir(root_dir) and bool(
        collect_codex_export_entries(root_dir)
    )


@router.post("/{chat_id}/export-ticket")
async def create_codex_export_ticket(
    chat_id: str,
    workspace: str = Query(default="main"),
    user=Depends(get_verified_user),
):
    """Émet un ticket éphémère authentifié pour exporter un workspace ZIP."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id, fallback="")
    if not safe_uid or not safe_cid:
        raise HTTPException(
            status_code=400,
            detail="Identifiant utilisateur ou session invalide.",
        )

    ws = (workspace or "main").strip()
    if not is_codex_workspace_exportable(ws):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Export ZIP non pris en charge pour l'espace '{ws}' "
                "(autorisés : main, sandbox, generated)."
            ),
        )

    root_dir = resolve_codex_export_root(safe_uid, safe_cid, ws)
    has_files = await asyncio.to_thread(_has_exportable_files_sync, root_dir)
    if not has_files:
        raise HTTPException(
            status_code=404,
            detail="Aucun fichier exportable dans cet espace de travail.",
        )

    ticket, filename = _issue_export_ticket(safe_uid, safe_cid, ws)
    return JSONResponse(
        content={
            "ticket": ticket,
            "filename": filename,
            "expires_in": CODEX_EXPORT_TICKET_TTL_SEC,
        }
    )


@router.get("/export/{ticket}")
async def stream_codex_export_archive(ticket: str):
    """Streame l'archive ZIP d'un workspace via un ticket à usage unique."""
    entry = _consume_export_ticket((ticket or "").strip())
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket d'export invalide ou expiré.",
        )

    root_dir = resolve_codex_export_root(
        entry["user_id"], entry["chat_id"], entry["workspace"]
    )
    if not os.path.isdir(root_dir):
        raise HTTPException(
            status_code=404,
            detail="Espace de travail introuvable.",
        )

    filename = entry["filename"]
    return StreamingResponse(
        iter_codex_zip_stream(root_dir),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{filename}"; '
                f"filename*=UTF-8''{quote(filename, safe='')}"
            ),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{chat_id}/chats")
async def get_codex_chats(
    chat_id: str,
    user=Depends(get_verified_user),
):
    """Retourne la conversation courante et les autres conversations de l'utilisateur disposant d'un Codex ou de fichiers."""
    _owner_uid, safe_uid, chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", require_owner=True, allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    chats_data = await asyncio.to_thread(
        CodexRepo.get_user_codex_chats, safe_uid, safe_cid, True
    )
    if chat and is_channel_chat(getattr(chat, "meta", None)):
        def _is_current_entry(item) -> bool:
            return isinstance(item, dict) and bool(
                item.get("is_current")
                or item.get("chat_id") in (chat_id, safe_cid)
                or item.get("id") in (chat_id, safe_cid)
            )

        if isinstance(chats_data, list):
            chats_data = [item for item in chats_data if _is_current_entry(item)]
        elif isinstance(chats_data, dict) and isinstance(chats_data.get("chats"), list):
            chats_data = {
                **chats_data,
                "chats": [item for item in chats_data["chats"] if _is_current_entry(item)],
            }
    return JSONResponse(content=chats_data)


@router.get("/{chat_id}/tree")
async def get_codex_tree(
    chat_id: str,
    workspace: str = Query(default="main"),
    path: str = Query(default=""),
    user=Depends(get_verified_user),
):
    """Retourne l'arborescence du répertoire pour l'espace de travail ou le conteneur de fichiers."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws != "files" and ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(status_code=400, detail=f"Espace de travail Codex invalide : '{ws}'")

    if ws == "files":
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        target_dir = _resolve_safe_files_path(safe_uid, files_dir, path, allow_empty=True)
        entries = await asyncio.to_thread(_list_files_entries_sync, files_dir, target_dir, safe_uid)
        return JSONResponse(content={
            "workspace": "files",
            "writable": False,
            "workspaces": ECHO_CODEX_WORKSPACES,
            "entries": entries,
            "path": path,
        })

    try:
        raw_entries = await asyncio.to_thread(_list_repo_dir_sync, safe_uid, safe_cid, ws, path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    entries = []
    for item in raw_entries:
        if isinstance(item, dict):
            rel_p = str(
                item.get("path") or item.get("filename") or item.get("name") or ""
            ).replace("\\", "/").strip("/")
            base_name = item.get("name") or (rel_p.rsplit("/", 1)[-1] if rel_p else "")
            raw_type = str(item.get("type") or "file").lower()
            norm_type = "directory" if raw_type in ("directory", "dir", "folder") else "file"
            mime, _ = mimetypes.guess_type(base_name)
            entries.append({
                **item,
                "name": base_name,
                "path": rel_p,
                "filename": rel_p,
                "type": norm_type,
                "mime": item.get("mime") or (mime or "application/octet-stream"),
            })
        elif isinstance(item, str):
            rel_p = item.replace("\\", "/").strip("/")
            base_name = rel_p.rsplit("/", 1)[-1] if rel_p else rel_p
            mime, _ = mimetypes.guess_type(base_name)
            entries.append({
                "name": base_name,
                "path": rel_p,
                "filename": rel_p,
                "type": "file",
                "size": 0,
                "mime": mime or "application/octet-stream",
            })
    writable = is_codex_workspace_generic_writable(ws)
    return JSONResponse(content={
        "workspace": ws,
        "writable": writable,
        "workspaces": ECHO_CODEX_WORKSPACES,
        "entries": entries,
        "path": path,
    })


@router.get("/{chat_id}/file")
async def get_codex_file(
    chat_id: str,
    workspace: str = Query(default="main"),
    path: str = Query(default=""),
    commit: Optional[str] = Query(default=None),
    user=Depends(get_verified_user),
):
    """Lit un fichier du dépôt Codex ou du conteneur de fichiers avec métadonnées."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if not path:
        raise HTTPException(status_code=400, detail="Le paramètre 'path' est obligatoire.")

    if ws == "files":
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        target_file = _resolve_safe_files_path(safe_uid, files_dir, path, allow_empty=False)
        if not os.path.isfile(target_file):
            raise HTTPException(status_code=404, detail="Fichier introuvable.")
        payload_res = await asyncio.to_thread(_read_files_entry_sync, target_file, path)
        return JSONResponse(content=payload_res)

    if ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(status_code=400, detail=f"Espace de travail invalide : '{ws}'")

    try:
        res = await asyncio.to_thread(_read_repo_file_sync, safe_uid, safe_cid, ws, path, commit)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if res is None:
        raise HTTPException(status_code=404, detail="Fichier introuvable dans le dépôt Codex.")

    mime_guessed, _ = mimetypes.guess_type(path)
    if res.get("is_binary"):
        raw_content = res.get("content") or ""
        if isinstance(raw_content, bytes):
            raw_bytes = raw_content[:4096]
        else:
            raw_bytes = str(raw_content).encode("latin-1", errors="replace")[:4096]
        res["hex_preview"] = _format_hex_preview(raw_bytes)
        res["content"] = None
        res["mime_type"] = mime_guessed or "application/octet-stream"
    else:
        res.setdefault("mime_type", mime_guessed or "text/plain")

    res["language"] = CodexRepo.detect_language(path, None if res.get("is_binary") else res.get("content"))
    return JSONResponse(content=res)


@router.put("/{chat_id}/file")
async def save_codex_file(
    chat_id: str,
    payload: FileSavePayload,
    user=Depends(get_verified_user),
):
    """Crée ou met à jour un fichier dans un workspace modifiable (main, sandbox) avec commit Git Dulwich."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace de travail '{ws}' est en lecture seule ou réservé aux générateurs spécialisés.",
        )

    clean_path = payload.path.strip().lstrip("/\\")
    if not clean_path:
        raise HTTPException(status_code=400, detail="Chemin de fichier invalide.")

    author = getattr(user, "name", None) or getattr(user, "email", None) or "ECHO Codex UI"

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        try:
            safe_rel = repo._secure_path(clean_path)
            msg = payload.message or f"Update {safe_rel} via Codex UI"
            commit_hash = await asyncio.to_thread(
                repo.commit_file, safe_rel, payload.content, msg, author=author
            )
        except CodexPathConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not commit_hash:
            raise HTTPException(status_code=500, detail="Échec de l'enregistrement ou du commit dans le dépôt Codex.")

        await sync_codex_registry_save(
            safe_uid,
            safe_cid,
            ws,
            safe_rel,
            commit_hash,
            msg,
            repo_base_dir=repo.repo_path,
        )

    return JSONResponse(content={
        "success": True,
        "commit": commit_hash,
        "path": safe_rel,
        "workspace": ws,
    })


@router.delete("/{chat_id}/file")
async def delete_codex_file(
    chat_id: str,
    workspace: str = Query(default="main"),
    path: str = Query(default=""),
    recursive: bool = Query(default=True),
    user=Depends(get_verified_user),
):
    """Supprime un fichier, plan ou média généré, ou détache un fichier utilisateur de la conversation."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if not is_codex_domain_user_deletable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace de travail '{ws}' est en lecture seule.",
        )

    clean_path = path.strip().lstrip("/\\")
    if not clean_path:
        raise HTTPException(status_code=400, detail="Chemin de fichier invalide.")

    if ws == CODEX_FILES_DOMAIN_NAME:
        async with get_codex_lock(safe_uid, safe_cid):
            try:
                unlink_res = await asyncio.to_thread(
                    EchoStorageProvider.unlink_file_from_chat,
                    safe_uid,
                    safe_cid,
                    clean_path,
                )
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            if not unlink_res.get("found"):
                raise HTTPException(
                    status_code=404,
                    detail=f"Fichier '{clean_path}' introuvable dans '{ws}'.",
                )

        detached_file_ids = await Chats.detach_files_from_chat(
            chat_id, unlink_res.get("file_ids", [])
        )
        await asyncio.to_thread(
            _safe_record_removal_aec,
            safe_uid,
            safe_cid,
            unlink_res.get("resource_type"),
            ", ".join(unlink_res.get("deleted") or [unlink_res["path"]]),
            resource_id=(unlink_res.get("file_ids") or [None])[0],
            workspace=ws,
        )
        return JSONResponse(content={
            "success": True,
            "commit": None,
            "deleted": unlink_res["deleted"],
            "detached_file_ids": detached_file_ids,
            "path": unlink_res["path"],
            "workspace": ws,
        })

    if ws == CODEX_WORKSPACE_PLANS:
        async with get_codex_lock(safe_uid, safe_cid):
            repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
            try:
                safe_rel = repo._secure_path(clean_path)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))

            target_abs = os.path.join(repo.repo_path, *safe_rel.split("/"))
            if os.path.isdir(target_abs):
                raise HTTPException(
                    status_code=400,
                    detail="La suppression de dossier n'est pas autorisée dans 'plans'.",
                )

            parent_dir, base_name = posixpath.split(safe_rel)
            if base_name.startswith("tasks_"):
                plan_base = base_name[len("tasks_"):]
                tasks_base = base_name
            else:
                plan_base = base_name
                tasks_base = f"tasks_{base_name}"
            plan_rel = posixpath.join(parent_dir, plan_base) if parent_dir else plan_base
            tasks_rel = posixpath.join(parent_dir, tasks_base) if parent_dir else tasks_base

            plan_abs = os.path.join(repo.repo_path, *plan_rel.split("/"))
            tasks_abs = os.path.join(repo.repo_path, *tasks_rel.split("/"))
            if not os.path.lexists(plan_abs) and not os.path.lexists(tasks_abs):
                raise HTTPException(status_code=404, detail=f"Plan '{safe_rel}' introuvable.")

            plan_id: Optional[str] = None
            if os.path.lexists(plan_abs):
                plan_data = await asyncio.to_thread(repo.read_file, plan_rel)
                plan_text = (
                    (plan_data.get("content") or "")
                    if isinstance(plan_data, dict)
                    else str(plan_data or "")
                )
                if plan_text:
                    fm_match = _PLAN_FRONTMATTER_RE.match(plan_text)
                    if fm_match:
                        fm_body = fm_match.group(2)
                        status_match = _PLAN_STATUS_RE.search(fm_body)
                        if status_match and status_match.group(1).strip().lower() == "executing":
                            raise HTTPException(
                                status_code=409,
                                detail="Impossible de supprimer un plan en cours d'exécution.",
                            )
                        id_match = _PLAN_ID_RE.search(fm_body)
                        if id_match:
                            plan_id = id_match.group(1).strip()

            state = EchoStateManager(safe_uid, safe_cid)
            if not plan_id:
                expected_sp = f"codex/plans/{plan_rel}"
                plan_resources = await asyncio.to_thread(
                    state.get_resources, workspace=CODEX_WORKSPACE_PLANS
                )
                for res_item in plan_resources or []:
                    if res_item.get("storage_path") == expected_sp:
                        plan_id = res_item.get("id")
                        break
            if not plan_id and plan_base.startswith("plan-") and "_" in plan_base:
                plan_id = plan_base.split("_", 1)[0]

            deleted_paths: list[str] = []
            last_commit: Optional[str] = None
            for rel, abs_path in ((plan_rel, plan_abs), (tasks_rel, tasks_abs)):
                if os.path.lexists(abs_path):
                    del_res = await asyncio.to_thread(
                        repo.delete_file, rel, f"Delete {rel} via Codex UI", False
                    )
                    if del_res is not None:
                        last_commit = del_res[0]
                        if del_res[1]:
                            deleted_paths.extend(del_res[1])

            if plan_id:
                await asyncio.to_thread(state.delete_resource, plan_id)
            await sync_codex_registry_delete(safe_uid, safe_cid, ws, deleted_paths)
            await asyncio.to_thread(
                _safe_record_removal_aec,
                safe_uid,
                safe_cid,
                "plan",
                plan_rel,
                resource_id=plan_id,
                workspace=ws,
            )

        return JSONResponse(content={
            "success": True,
            "commit": last_commit,
            "deleted": deleted_paths,
            "path": safe_rel,
            "workspace": ws,
        })

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        try:
            safe_rel = repo._secure_path(clean_path)
            target_abs = os.path.join(repo.repo_path, *safe_rel.split("/"))
            is_dir = os.path.isdir(target_abs)

            state: Optional[EchoStateManager] = None
            main_snapshot: dict[str, str] = {}
            if ws == CODEX_WORKSPACE_MAIN:
                state = EchoStateManager(safe_uid, safe_cid)
                prefix = "codex/main/"
                exact_sp = f"{prefix}{safe_rel}"
                dir_prefix_sp = f"{exact_sp}/"
                existing_resources = await asyncio.to_thread(state.get_resources, workspace=ws)
                for item in existing_resources or []:
                    sp = item.get("storage_path") or ""
                    rid = item.get("id")
                    if not rid:
                        continue
                    if sp == exact_sp or (is_dir and sp.startswith(dir_prefix_sp)):
                        main_snapshot[sp[len(prefix):]] = rid

            res = await asyncio.to_thread(
                repo.delete_file, safe_rel, f"Delete {safe_rel} via Codex UI", recursive
            )
        except CodexDirectoryNotEmptyError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if res is None:
            raise HTTPException(status_code=404, detail="Fichier introuvable ou erreur de suppression dans le Codex.")

        if ws in (CODEX_WORKSPACE_MAIN, CODEX_WORKSPACE_GENERATED):
            await sync_codex_registry_delete(
                safe_uid,
                safe_cid,
                ws,
                res[1],
                dir_rel_path=safe_rel if is_dir else None,
            )

        if res[1]:
            if ws == CODEX_WORKSPACE_GENERATED:
                await asyncio.to_thread(
                    _safe_record_removal_aec,
                    safe_uid,
                    safe_cid,
                    "generated",
                    ", ".join(res[1]),
                    workspace=ws,
                )
            elif ws == CODEX_WORKSPACE_MAIN and state is not None:
                reverted_paths: list[str] = []
                deleted_only_paths: list[str] = []
                for del_rel in res[1]:
                    rid = main_snapshot.get(del_rel)
                    reverted = False
                    if rid:
                        cur_res = await asyncio.to_thread(state.get_resource, rid)
                        if cur_res:
                            cur_sp = cur_res.get("storage_path") or ""
                            if cur_res.get("git_tracked") == 0 and not str(cur_sp).startswith("codex/"):
                                reverted = True
                    if reverted:
                        reverted_paths.append(del_rel)
                    else:
                        deleted_only_paths.append(del_rel)
                if reverted_paths:
                    await asyncio.to_thread(
                        _safe_record_removal_aec,
                        safe_uid,
                        safe_cid,
                        "codex",
                        ", ".join(reverted_paths),
                        workspace=ws,
                        reverted_to_vault=True,
                    )
                if deleted_only_paths:
                    await asyncio.to_thread(
                        _safe_record_removal_aec,
                        safe_uid,
                        safe_cid,
                        "codex",
                        ", ".join(deleted_only_paths),
                        workspace=ws,
                        reverted_to_vault=False,
                    )
        elif ws == CODEX_WORKSPACE_SANDBOX:
            pass

    return JSONResponse(content={
        "success": True,
        "commit": res[0],
        "deleted": res[1],
        "path": safe_rel,
        "workspace": ws,
    })


@router.get("/{chat_id}/log")
async def get_codex_log(
    chat_id: str,
    workspace: str = Query(default="main"),
    path: str = Query(default=""),
    limit: int = Query(default=30, ge=1, le=100),
    user=Depends(get_verified_user),
):
    """Retourne l'historique des commits Dulwich pour l'espace de travail ou un fichier spécifique."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws == "files":
        return JSONResponse(content={"workspace": "files", "logs": []})

    if ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(status_code=400, detail=f"Espace de travail invalide : '{ws}'")

    def _get_log_sync() -> list:
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        return repo.get_log(filename=path if path else None, limit=limit)

    logs = await asyncio.to_thread(_get_log_sync)
    return JSONResponse(content={
        "workspace": ws,
        "path": path,
        "logs": logs,
    })


@router.get("/{chat_id}/diff")
async def get_codex_diff(
    chat_id: str,
    commit_a: str = Query(...),
    commit_b: Optional[str] = Query(default=None),
    workspace: str = Query(default="main"),
    user=Depends(get_verified_user),
):
    """Retourne le diff textuel unifié entre deux commits Dulwich."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws == "files":
        return JSONResponse(content={"diff": "", "workspace": "files"})

    if ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(status_code=400, detail=f"Espace de travail invalide : '{ws}'")

    def _get_diff_sync() -> str:
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        return repo.get_diff(commit_a, commit_b if commit_b else None)

    diff_text = await asyncio.to_thread(_get_diff_sync)
    return JSONResponse(content={"diff": diff_text, "workspace": ws})


def _resolve_download_media_type(filename_or_path: str) -> str:
    """Résout le MIME de téléchargement en forçant octet-stream sur HTML/SVG (défense XSS)."""
    ext = os.path.splitext(filename_or_path)[1].lower()
    guessed = (
        _CODEX_FALLBACK_MIME_BY_EXT.get(ext)
        or mimetypes.guess_type(filename_or_path)[0]
    )
    if not guessed or guessed.lower() in _UNSAFE_INLINE_MIMES:
        return "application/octet-stream"
    return guessed


@router.get("/{chat_id}/download")
async def download_codex_file(
    chat_id: str,
    workspace: str = Query(default="main"),
    path: str = Query(default=""),
    commit: Optional[str] = Query(default=None),
    user=Depends(get_verified_user),
):
    """Télécharge un fichier Codex ou de session avec protection anti-traversal."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()
    commit_ref = (commit or "").strip()

    if not path:
        raise HTTPException(status_code=400, detail="Le paramètre 'path' est obligatoire.")

    if commit_ref:
        if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_versioned(ws):
            raise HTTPException(
                status_code=400,
                detail=f"L'espace '{ws}' n'est pas versionné par Git.",
            )
        try:
            hist = await asyncio.to_thread(
                _read_repo_file_sync, safe_uid, safe_cid, ws, path, commit_ref
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if hist is None:
            raise HTTPException(status_code=404, detail="Fichier ou commit introuvable.")
        raw_text = hist.get("content") or ""
        raw_bytes = (
            raw_text.encode("latin-1")
            if hist.get("is_binary")
            else raw_text.encode("utf-8")
        )
        base_name = (
            os.path.basename(path.replace("\\", "/"))
            .replace('"', "_")
            .replace("\r", "")
            .replace("\n", "")
            or "download"
        )
        return Response(
            content=raw_bytes,
            media_type=_resolve_download_media_type(base_name),
            headers={
                "Content-Disposition": f'attachment; filename="{base_name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    if ws == "files":
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        target_path = _resolve_safe_files_path(safe_uid, files_dir, path, allow_empty=False)
        if not os.path.isfile(target_path):
            raise HTTPException(status_code=404, detail="Fichier introuvable sur le disque.")
    elif ws in ECHO_CODEX_WORKSPACES:
        def _resolve_repo_download_path() -> str:
            repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
            _, abs_target = resolve_confined_codex_path(
                repo.repo_path, path, workspace=ws, allow_empty=False
            )
            return abs_target

        try:
            target_path = await asyncio.to_thread(_resolve_repo_download_path)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if os.path.islink(target_path) or not os.path.isfile(target_path):
            raise HTTPException(status_code=404, detail="Fichier introuvable sur le disque.")
    else:
        raise HTTPException(status_code=400, detail=f"Espace de travail invalide : '{ws}'")

    media_type = _resolve_download_media_type(target_path)

    return FileResponse(
        path=target_path,
        filename=os.path.basename(target_path),
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/{chat_id}/mkdir")
async def mkdir_codex(
    chat_id: str,
    payload: MkdirPayload,
    user=Depends(get_verified_user),
):
    """Crée un dossier dans un espace de travail Codex inscriptible."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace '{ws}' est en lecture seule.",
        )

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        try:
            safe_rel, created = await asyncio.to_thread(repo.create_directory, payload.path)
        except (CodexPathConflictError, FileExistsError) as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    return JSONResponse(content={"status": "created", "workspace": ws, "path": safe_rel, "created": created})


@router.post("/{chat_id}/rename")
async def rename_codex(
    chat_id: str,
    payload: RenamePayload,
    user=Depends(get_verified_user),
):
    """Renomme ou déplace un fichier/dossier dans un espace Codex inscriptible."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace '{ws}' est en lecture seule.",
        )

    rename_msg = f"Renommage UI : {payload.old_path} -> {payload.new_path}"
    author = getattr(user, "name", None) or "Utilisateur"

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        try:
            move_res = await asyncio.to_thread(
                repo.move_entry,
                payload.old_path,
                payload.new_path,
                rename_msg,
                author,
                False,
            )
        except CodexPathConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if move_res is None:
            raise HTTPException(
                status_code=400,
                detail="Impossible de renommer (source introuvable ou cible déjà existante).",
            )

        await sync_codex_registry_relocate(
            safe_uid,
            safe_cid,
            ws,
            move_res["moved_pairs"],
            move_res["commit_hash"],
            rename_msg,
            overwrite=False,
            repo_base_dir=repo.repo_path,
        )

    return JSONResponse(
        content={
            "status": "renamed",
            "workspace": ws,
            "old_path": move_res["old_path"],
            "new_path": move_res["new_path"],
            "commit_hash": move_res["commit_hash"],
        }
    )


@router.post("/{chat_id}/restore")
async def restore_codex_file(
    chat_id: str,
    payload: RestorePayload,
    user=Depends(get_verified_user),
):
    """Restaure un fichier à un commit historique dans un espace Codex inscriptible."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace '{ws}' est en lecture seule.",
        )

    if not is_codex_workspace_versioned(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace '{ws}' n'est pas versionné par Git.",
        )

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        try:
            safe_rel = repo._secure_path(payload.path)
            restore_msg = f"Restauration UI de {safe_rel} au commit {payload.commit_hash[:12]}"
            hist = await asyncio.to_thread(repo.read_file_at_commit, safe_rel, payload.commit_hash)
            if hist is None:
                raise HTTPException(
                    status_code=404,
                    detail="Fichier ou commit introuvable pour restauration.",
                )
            commit_hash = await asyncio.to_thread(
                repo.commit_file,
                safe_rel,
                hist.get("content", ""),
                message=restore_msg,
                author=getattr(user, "name", None) or "Utilisateur",
                is_binary=hist.get("is_binary"),
            )
        except CodexPathConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        await sync_codex_registry_save(
            safe_uid,
            safe_cid,
            ws,
            safe_rel,
            commit_hash or "",
            restore_msg,
            repo_base_dir=repo.repo_path,
        )

    return JSONResponse(
        content={
            "status": "restored",
            "workspace": ws,
            "path": safe_rel,
            "restored_from": payload.commit_hash,
            "commit_hash": commit_hash,
        }
    )


@router.post("/{chat_id}/upload")
async def upload_codex_file(
    chat_id: str,
    file: UploadFile = File(...),
    workspace: str = Form(default="main"),
    path: str = Form(default=""),
    user=Depends(get_verified_user),
):
    """Importe un fichier (texte ou binaire) dans un espace Codex inscriptible avec commit Git Dulwich."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace '{ws}' est en lecture seule.",
        )

    raw_filename = os.path.basename((file.filename or "").replace("\\", "/").strip())
    if not raw_filename or raw_filename in (".", ".."):
        raise HTTPException(status_code=400, detail="Nom de fichier invalide.")

    clean_dir = (path or "").replace("\\", "/").strip("/")
    target_rel_path = f"{clean_dir}/{raw_filename}" if clean_dir else raw_filename
    parts = [p for p in target_rel_path.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=400, detail="Chemin cible invalide.")
    normalized_rel_path = "/".join(parts)

    raw_bytes = await file.read()
    author = getattr(user, "name", None) or getattr(user, "email", None) or "Utilisateur"

    async with get_codex_lock(safe_uid, safe_cid):
        repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
        try:
            safe_rel = repo._secure_path(normalized_rel_path)
            upload_msg = f"Import UI : {safe_rel}"
            commit_hash = await asyncio.to_thread(
                repo.commit_file,
                safe_rel,
                raw_bytes,
                upload_msg,
                author=author,
            )
        except CodexPathConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        await sync_codex_registry_save(
            safe_uid,
            safe_cid,
            ws,
            safe_rel,
            commit_hash or "",
            upload_msg,
            repo_base_dir=repo.repo_path,
        )

    return JSONResponse(
        content={
            "status": "uploaded",
            "workspace": ws,
            "path": safe_rel,
            "size_bytes": len(raw_bytes),
            "commit_hash": commit_hash,
        }
    )


@router.post("/{chat_id}/ai-edit")
async def ai_edit_codex_file(
    chat_id: str,
    payload: AiEditPayload,
    user=Depends(get_verified_user),
):
    """Exécute une édition LLM one-shot sur un fichier Codex (sans commit automatique)."""
    _owner_uid, safe_uid, _chat = await resolve_authorized_chat_owner(
        chat_id, user, permission="write", require_owner=True, allow_unsaved_owner=True
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=f"L'espace '{ws}' est en lecture seule.",
        )

    clean_path = payload.path.strip().lstrip("/\\")
    parts = [p for p in clean_path.replace("\\", "/").split("/") if p]
    if not clean_path or not parts or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=400, detail="Chemin de fichier invalide.")

    raw_instruction = (payload.instruction or "").strip()
    if payload.quick_action:
        qa_key = payload.quick_action.strip()
        if qa_key not in CODEX_QUICK_ACTIONS:
            raise HTTPException(status_code=400, detail=f"Action rapide Codex inconnue : '{qa_key}'")
        qa_text = CODEX_QUICK_ACTIONS[qa_key]
        effective_instruction = f"{qa_text}\n\n{raw_instruction}" if raw_instruction else qa_text
    else:
        effective_instruction = raw_instruction

    if not effective_instruction:
        raise HTTPException(status_code=400, detail="Une instruction ou une action rapide est obligatoire.")

    target_model = (payload.model or "MODEL_APOLLO").strip() or "MODEL_APOLLO"
    if target_model not in _ALLOWED_AI_EDIT_MODELS or target_model not in ECHO_MODELS_REGISTRY:
        raise HTTPException(status_code=400, detail=f"Modèle Codex AI non autorisé : '{target_model}'")

    lang = (payload.language or "").strip() or CodexRepo.detect_language(clean_path)

    user_prompt = f"## Document complet\n```{lang}\n{payload.content}\n```\n"
    if payload.selection and payload.selection.strip():
        user_prompt += f"\n## Sélection ciblée\n```{lang}\n{payload.selection}\n```\n"
    user_prompt += f"\n## Instruction\n{effective_instruction}"

    payload_llm = {
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": get_generation_config(target_model, override_thinking="medium"),
        "systemInstruction": {
            "parts": [{"text": SYS_CODEX_EDIT.format(filename=clean_path, language=lang)}]
        },
    }

    data, model_key, _reason = await EchoGeminiClient.call_cascade(
        target_model_key=target_model,
        payload=payload_llm,
        user_id=safe_uid,
        metadata=None,
        events=None,
        timeout=ECHO_CODEX_EDIT_TIMEOUT,
        chat_id=safe_cid,
        include_thoughts=False,
    )

    if not data:
        raise HTTPException(status_code=502, detail="L'éditeur Codex AI n'a produit aucun résultat.")

    candidates = data.get("candidates", [])
    if not candidates or not candidates[0].get("content"):
        raise HTTPException(status_code=502, detail="Réponse LLM invalide pour l'édition Codex AI.")

    parts_llm = candidates[0]["content"].get("parts", [])
    text_parts = [p.get("text", "") for p in parts_llm if not p.get("thought")]
    modified_content = "".join(text_parts).strip()

    if modified_content.startswith("```"):
        lines = modified_content.split("\n")
        if len(lines) >= 3 and lines[-1].strip() == "```":
            modified_content = "\n".join(lines[1:-1])

    if not modified_content:
        raise HTTPException(status_code=502, detail="L'éditeur Codex AI a retourné un contenu vide.")

    return JSONResponse(
        content={
            "status": "ok",
            "modified_content": modified_content,
            "model_used": model_key or target_model,
            "path": clean_path,
            "workspace": ws,
        }
    )
