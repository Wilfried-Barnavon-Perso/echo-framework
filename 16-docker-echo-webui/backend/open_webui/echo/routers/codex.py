# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Codex Router
author: Wilfried BARNAVON
version: 6.68.21.1
description: Routeur FastAPI pour dépôts Codex et conteneurs de session (/echo/v1/codex).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.21.1: Découplage de open_webui.models.chats vers echo_host_store (HostChats, is_channel_chat).
# 6.51.3.3: Edition assistee Codex routee via engines.dispatch_tool_cascade.
# 6.48.1.2: Marquage binaire forcé des fichiers OOXML (même vides) dans _read_files_entry_sync et résolution d'extension Office prioritaire dans preview_codex_office_file.  # noqa: E501
# 6.48.1.1: Support MIME OOXML (SSOT CONVERTIBLE_OFFICE_EXTENSIONS) et endpoint GET /{chat_id}/office-preview via MarkItDown.  # noqa: E501
# 6.45.1.1: Résolution du nom propre Files depuis session.db::echo_resources, filtrage des artefacts internes, tri chronologique décroissant, et nom propre dans /file et /download.  # noqa: E501

from __future__ import annotations

import asyncio
import inspect
import logging
import mimetypes
import os
import posixpath
import re
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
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
from open_webui.utils.auth import get_verified_user

ensure_echo_sys_path()
try:
    from echo_host_store import HostChats as Chats, is_channel_chat  # type: ignore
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
        CONVERTIBLE_OFFICE_EXTENSIONS,
        ECHO_CODEX_EDIT_TIMEOUT,
        ECHO_CODEX_WORKSPACES,
        ECHO_MODELS_REGISTRY,
        get_generation_config,
        is_codex_domain_user_deletable,
        is_codex_workspace_exportable,
        is_codex_workspace_generic_writable,
        is_codex_workspace_versioned,
    )
    from engines import dispatch_tool_cascade  # type: ignore
    from engines.specs import LANE_INTERACTIVE  # type: ignore
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
    from echo_paths import (  # type: ignore
        extract_clean_filename,
        get_codex_lock,
        get_echo_db_path,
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
    from echo_host_store import HostChats as Chats, is_channel_chat  # type: ignore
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
        CONVERTIBLE_OFFICE_EXTENSIONS,
        ECHO_CODEX_EDIT_TIMEOUT,
        ECHO_CODEX_WORKSPACES,
        ECHO_MODELS_REGISTRY,
        get_generation_config,
        is_codex_domain_user_deletable,
        is_codex_workspace_exportable,
        is_codex_workspace_generic_writable,
        is_codex_workspace_versioned,
    )
    from engines import dispatch_tool_cascade  # type: ignore
    from engines.specs import LANE_INTERACTIVE  # type: ignore
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
    from echo_paths import (  # type: ignore
        extract_clean_filename,
        get_codex_lock,
        get_echo_db_path,
        get_echo_global_path,
        get_echo_session_path,
        resolve_confined_codex_path,
        sanitize_echo_id,
    )
    from echo_prompts import SYS_CODEX_EDIT  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore

try:
    from open_webui.echo.http_utils import resolve_api_lang  # type: ignore
except ImportError:
    def resolve_api_lang(request: Any = None, user: Any = None) -> str:
        if request is not None:
            cookies = getattr(request, "cookies", None) or {}
            headers = getattr(request, "headers", None) or {}
            cookie_val = cookies.get(ECHO_LOCALE_COOKIE_NAME) if hasattr(cookies, "get") else None
            has_cookie = isinstance(cookie_val, str) and bool(cookie_val.strip())
            has_accept = hasattr(headers, "items") and any(
                isinstance(k, str) and k.lower() == "accept-language" and isinstance(v, str) and v.strip()
                for k, v in headers.items()
            )
            if has_cookie or has_accept:
                return resolve_request_lang(headers, cookies)
        uid = getattr(user, "id", None) if user is not None else None
        if uid is None and isinstance(user, dict):
            uid = user.get("id")
        if uid:
            bcp47, _ = resolve_user_locale_tz(str(uid), None)
            return normalize_lang(bcp47)
        return normalize_lang(get_default_locale())

log = logging.getLogger(__name__)

router = APIRouter()

_RESOLVE_OWNER_ACCEPTS_REQUEST = (
    "request" in inspect.signature(resolve_authorized_chat_owner).parameters
)
_UNLINK_ACCEPTS_LANG = (
    "lang" in inspect.signature(EchoStorageProvider.unlink_file_from_chat).parameters
)


async def _resolve_owner(
    chat_id: str,
    user: Any,
    *,
    permission: str = "read",
    require_owner: bool = False,
    allow_unsaved_owner: bool = False,
    request: Any = None,
):
    if _RESOLVE_OWNER_ACCEPTS_REQUEST:
        return await resolve_authorized_chat_owner(
            chat_id,
            user,
            permission=permission,
            require_owner=require_owner,
            allow_unsaved_owner=allow_unsaved_owner,
            request=request,
        )
    return await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission=permission,
        require_owner=require_owner,
        allow_unsaved_owner=allow_unsaved_owner,
    )

_PLAN_FRONTMATTER_RE = re.compile(r"^(---\r?\n)(.*?)(\r?\n---(?:\r?\n|$))", re.DOTALL)
_PLAN_STATUS_RE = re.compile(r"^status:\s*['\"]?([a-zA-Z0-9_-]+)['\"]?\s*$", re.MULTILINE)
_PLAN_ID_RE = re.compile(r"^plan_id:\s*['\"]?([a-zA-Z0-9_-]+)['\"]?\s*$", re.MULTILINE)


_safe_record_removal_aec = EchoStorageProvider.record_removal_aec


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
    **CONVERTIBLE_OFFICE_EXTENSIONS,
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


def _format_hex_preview(
    raw_bytes: bytes,
    limit: int = 4096,
    lang: Optional[str] = None,
) -> str:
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
        lines.append(t("echo.be.codex.hex_truncated", lang, count=len(raw_bytes) - limit))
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


def _is_internal_files_artifact(name: str) -> bool:
    """Retourne True pour les artéfacts internes temporaires ou convertis du dossier files."""
    return name.endswith("_converted.md") or (
        name.startswith("tmp_stream_") and name.endswith(".txt")
    )


def _load_session_files_resource_index(
    safe_uid: str,
    safe_cid: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """Charge l'index (by_id, by_basename) des ressources de session sans matérialiser session.db."""
    if not safe_uid or not safe_cid:
        return {}, {}
    db_path = get_echo_db_path(safe_uid, safe_cid)
    if not os.path.isfile(db_path):
        return {}, {}
    try:
        resources = EchoStateManager(user_id=safe_uid, chat_id=safe_cid).get_resources() or []
    except Exception:
        return {}, {}

    by_id: dict[str, tuple[str, str]] = {}
    by_basename: dict[str, tuple[str, str]] = {}
    for r in resources:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        rname = str(r.get("name") or "").strip()
        if rid and rname.startswith(f"{rid}_"):
            rname = rname[len(rid) + 1:]
        clean_name = os.path.basename(rname.replace("\\", "/").strip("/")) if rname else ""
        if rid and clean_name:
            by_id[rid] = (rid, clean_name)
        sp = str(r.get("storage_path") or "").strip()
        if sp and clean_name:
            by_basename[os.path.basename(sp)] = (rid, clean_name)
    return by_id, by_basename


def _resolve_files_display_meta(
    item_name: str,
    by_id: dict[str, tuple[str, str]],
    by_basename: dict[str, tuple[str, str]],
) -> tuple[str, str]:
    """Résout (display_name, file_id) d'une entrée du conteneur 'files'."""
    if item_name in by_basename:
        rid, cname = by_basename[item_name]
        return cname, rid
    if "_" in item_name:
        prefix, rest = item_name.split("_", 1)
        if prefix in by_id:
            rid, cname = by_id[prefix]
            return cname or rest, rid
    stem = os.path.splitext(item_name)[0]
    if stem and stem in by_id:
        rid, cname = by_id[stem]
        return cname or item_name, rid

    clean = extract_clean_filename(item_name)
    if clean != item_name and "_" in item_name:
        return clean, item_name.split("_", 1)[0]
    return item_name, ""


def _list_files_entries_sync(
    files_dir: str,
    target_dir: str,
    safe_uid: str = "",
    safe_cid: str = "",
) -> list[dict]:
    """Liste de manière synchrone les entrées du conteneur 'files' pour asyncio.to_thread."""
    entries: list[dict] = []
    if not os.path.isdir(target_dir):
        return entries

    by_id, by_basename = _load_session_files_resource_index(safe_uid, safe_cid)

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

    for item in os.scandir(target_dir):
        if item.is_symlink() and not _is_in_roots(os.path.realpath(item.path)):
            continue
        try:
            is_dir = item.is_dir()
            st = item.stat()
        except OSError:
            continue
        if not is_dir and _is_internal_files_artifact(item.name):
            continue
        rel_item_path = os.path.relpath(item.path, files_dir).replace("\\", "/")
        if is_dir:
            display_name, file_id = item.name, ""
            lang_detected = "folder"
        else:
            display_name, file_id = _resolve_files_display_meta(item.name, by_id, by_basename)
            lang_detected = CodexRepo.detect_language(display_name)
            if lang_detected == "plaintext" and display_name != item.name:
                fallback_lang = CodexRepo.detect_language(item.name)
                if fallback_lang != "plaintext":
                    lang_detected = fallback_lang
        mime = (
            mimetypes.guess_type(display_name)[0]
            or mimetypes.guess_type(item.name)[0]
            or "application/octet-stream"
        )
        entries.append({
            "name": display_name,
            "path": rel_item_path,
            "filename": rel_item_path,
            "file_id": file_id,
            "short_id": file_id[:8] if file_id else "",
            "type": "directory" if is_dir else "file",
            "lang": lang_detected,
            "size": st.st_size if not is_dir else 0,
            "mime": mime,
            "updated_at": int(st.st_mtime),
        })
    entries.sort(
        key=lambda e: (
            e["type"] != "directory",
            -int(e["updated_at"]),
            str(e["name"]).lower(),
            str(e["path"]).lower(),
        )
    )
    return entries


def _read_files_entry_sync(
    target_file: str,
    path: str,
    lang: Optional[str] = None,
    safe_uid: str = "",
    safe_cid: str = "",
) -> dict:
    """Lit un fichier du conteneur 'files' avec fallback aperçu hexadécimal."""
    st = os.stat(target_file)
    if safe_uid and safe_cid:
        by_id, by_basename = _load_session_files_resource_index(safe_uid, safe_cid)
        display_name, file_id = _resolve_files_display_meta(
            os.path.basename(target_file), by_id, by_basename
        )
    else:
        display_name, file_id = path, ""

    display_ext = os.path.splitext(display_name)[1].lower()
    target_ext = os.path.splitext(target_file)[1].lower()
    mime_type = (
        _CODEX_FALLBACK_MIME_BY_EXT.get(display_ext)
        or _CODEX_FALLBACK_MIME_BY_EXT.get(target_ext)
        or mimetypes.guess_type(display_name)[0]
        or mimetypes.guess_type(target_file)[0]
        or "application/octet-stream"
    )
    is_binary = False
    content = ""
    hex_preview = None
    if (
        display_ext in CONVERTIBLE_OFFICE_EXTENSIONS
        or target_ext in CONVERTIBLE_OFFICE_EXTENSIONS
    ):
        is_binary = True
        with open(target_file, "rb") as f:
            raw_bytes = f.read(4096)
        hex_preview = _format_hex_preview(raw_bytes, lang=lang)
    else:
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                content = f.read()
        except UnicodeDecodeError:
            is_binary = True
            with open(target_file, "rb") as f:
                raw_bytes = f.read(4096)
            hex_preview = _format_hex_preview(raw_bytes, lang=lang)

    content_or_none = None if is_binary else content
    detected_lang = CodexRepo.detect_language(display_name, content_or_none)
    if detected_lang == "plaintext" and display_name != path:
        fallback_lang = CodexRepo.detect_language(path, content_or_none)
        if fallback_lang != "plaintext":
            detected_lang = fallback_lang

    payload_res = {
        "path": path,
        "display_name": display_name,
        "file_id": file_id,
        "content": content_or_none,
        "is_binary": is_binary,
        "mime": mime_type,
        "mime_type": mime_type,
        "size_bytes": st.st_size,
        "total_lines": len(content.splitlines()) if not is_binary else 0,
        "language": detected_lang,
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Émet un ticket éphémère authentifié pour exporter un workspace ZIP."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id, fallback="")
    if not safe_uid or not safe_cid:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_user_or_session", lang),
        )

    ws = (workspace or "main").strip()
    if not is_codex_workspace_exportable(ws):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.export_unsupported_workspace", lang, workspace=ws),
        )

    root_dir = resolve_codex_export_root(safe_uid, safe_cid, ws)
    has_files = await asyncio.to_thread(_has_exportable_files_sync, root_dir)
    if not has_files:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.codex.no_exportable_files", lang),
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
async def stream_codex_export_archive(
    ticket: str,
    request: Request = None,
):
    """Streame l'archive ZIP d'un workspace via un ticket à usage unique."""
    lang = resolve_api_lang(request)
    entry = _consume_export_ticket((ticket or "").strip())
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.codex.invalid_export_ticket", lang),
        )

    root_dir = resolve_codex_export_root(
        entry["user_id"], entry["chat_id"], entry["workspace"]
    )
    if not os.path.isdir(root_dir):
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.codex.workspace_not_found", lang),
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Retourne la conversation courante et les autres conversations de l'utilisateur disposant d'un Codex ou de fichiers."""
    _owner_uid, safe_uid, chat = await _resolve_owner(
        chat_id,
        user,
        permission="read",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Retourne l'arborescence du répertoire pour l'espace de travail ou le conteneur de fichiers."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws != "files" and ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_workspace", lang, workspace=ws),
        )

    if ws == "files":
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        target_dir = _resolve_safe_files_path(safe_uid, files_dir, path, allow_empty=True)
        entries = await asyncio.to_thread(
            _list_files_entries_sync, files_dir, target_dir, safe_uid, safe_cid
        )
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Lit un fichier du dépôt Codex ou du conteneur de fichiers avec métadonnées."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if not path:
        raise HTTPException(status_code=400, detail=t("echo.be.codex.path_required", lang))

    if ws == "files":
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        target_file = _resolve_safe_files_path(safe_uid, files_dir, path, allow_empty=False)
        if not os.path.isfile(target_file):
            raise HTTPException(status_code=404, detail=t("echo.be.codex.file_not_found", lang))
        payload_res = await asyncio.to_thread(
            _read_files_entry_sync, target_file, path, lang, safe_uid, safe_cid
        )
        return JSONResponse(content=payload_res)

    if ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_workspace", lang, workspace=ws),
        )

    try:
        res = await asyncio.to_thread(_read_repo_file_sync, safe_uid, safe_cid, ws, path, commit)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if res is None:
        raise HTTPException(status_code=404, detail=t("echo.be.codex.file_not_found_repo", lang))

    mime_guessed = (
        _CODEX_FALLBACK_MIME_BY_EXT.get(os.path.splitext(path)[1].lower())
        or mimetypes.guess_type(path)[0]
    )
    if res.get("is_binary"):
        raw_content = res.get("content") or ""
        if isinstance(raw_content, bytes):
            raw_bytes = raw_content[:4096]
        else:
            raw_bytes = str(raw_content).encode("latin-1", errors="replace")[:4096]
        res["hex_preview"] = _format_hex_preview(raw_bytes, lang=lang)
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Crée ou met à jour un fichier dans un workspace modifiable (main, sandbox) avec commit Git Dulwich."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_ro_or_specialized", lang, workspace=ws),
        )

    clean_path = payload.path.strip().lstrip("/\\")
    if not clean_path:
        raise HTTPException(status_code=400, detail=t("echo.be.codex.invalid_file_path", lang))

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
            raise HTTPException(status_code=500, detail=t("echo.be.codex.save_commit_failed", lang))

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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Supprime un fichier, plan ou média généré, ou détache un fichier utilisateur de la conversation."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if not is_codex_domain_user_deletable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_readonly", lang, workspace=ws),
        )

    clean_path = path.strip().lstrip("/\\")
    if not clean_path:
        raise HTTPException(status_code=400, detail=t("echo.be.codex.invalid_file_path", lang))

    if ws == CODEX_FILES_DOMAIN_NAME:
        async with get_codex_lock(safe_uid, safe_cid):
            try:
                if _UNLINK_ACCEPTS_LANG:
                    unlink_res = await asyncio.to_thread(
                        EchoStorageProvider.unlink_file_from_chat,
                        safe_uid,
                        safe_cid,
                        clean_path,
                        lang,
                    )
                else:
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
                    detail=t(
                        "echo.be.codex.file_not_found_in_workspace",
                        lang,
                        path=clean_path,
                        workspace=ws,
                    ),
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
                    detail=t("echo.be.codex.plans_dir_delete_forbidden", lang),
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
                raise HTTPException(
                    status_code=404,
                    detail=t("echo.be.codex.plan_not_found", lang, path=safe_rel),
                )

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
                                detail=t("echo.be.codex.plan_executing_delete_forbidden", lang),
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
            if plan_id:
                try:
                    import echo_tasks
                    await echo_tasks.clear_ui_tasks_if_plan(safe_cid, plan_id, user_id=safe_uid)
                except Exception:
                    pass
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
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.delete_failed_or_not_found", lang),
            )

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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Retourne l'historique des commits Dulwich pour l'espace de travail ou un fichier spécifique."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws == "files":
        return JSONResponse(content={"workspace": "files", "logs": []})

    if ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_workspace", lang, workspace=ws),
        )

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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Retourne le diff textuel unifié entre deux commits Dulwich."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws == "files":
        return JSONResponse(content={"diff": "", "workspace": "files"})

    if ws not in ECHO_CODEX_WORKSPACES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_workspace", lang, workspace=ws),
        )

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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Télécharge un fichier Codex ou de session avec protection anti-traversal."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()
    commit_ref = (commit or "").strip()

    if not path:
        raise HTTPException(status_code=400, detail=t("echo.be.codex.path_required", lang))

    if commit_ref:
        if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_versioned(ws):
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.codex.workspace_not_versioned", lang, workspace=ws),
            )
        try:
            hist = await asyncio.to_thread(
                _read_repo_file_sync, safe_uid, safe_cid, ws, path, commit_ref
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if hist is None:
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.file_or_commit_not_found", lang),
            )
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
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.file_not_found_on_disk", lang),
            )

        def _resolve_files_download_name() -> str:
            by_id, by_basename = _load_session_files_resource_index(safe_uid, safe_cid)
            dname, _ = _resolve_files_display_meta(
                os.path.basename(target_path), by_id, by_basename
            )
            return dname

        display_name = await asyncio.to_thread(_resolve_files_download_name)
        download_filename = (
            os.path.basename(display_name.replace("\\", "/").strip("/"))
            or os.path.basename(target_path)
        )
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
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.file_not_found_on_disk", lang),
            )
        download_filename = os.path.basename(target_path)
    else:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_workspace", lang, workspace=ws),
        )

    media_type = _resolve_download_media_type(download_filename)
    if media_type == "application/octet-stream" and download_filename != os.path.basename(target_path):
        dl_ext = os.path.splitext(download_filename)[1].lower()
        dl_guessed = (
            _CODEX_FALLBACK_MIME_BY_EXT.get(dl_ext)
            or mimetypes.guess_type(download_filename)[0]
        )
        if not dl_guessed or dl_guessed.lower() not in _UNSAFE_INLINE_MIMES:
            media_type = _resolve_download_media_type(target_path)

    return FileResponse(
        path=target_path,
        filename=download_filename,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


_CODEX_OFFICE_PREVIEW_MAX_BYTES = 25 * 1024 * 1024
_CODEX_OFFICE_PREVIEW_MAX_CHARS = 250_000


def _convert_office_to_markdown_sync(
    file_path: str,
    max_chars: int = _CODEX_OFFICE_PREVIEW_MAX_CHARS,
) -> tuple[str, bool]:
    """Convertit un document Office sur disque en Markdown via MarkItDown."""
    from markitdown import MarkItDown

    result = MarkItDown().convert(file_path)
    text = (getattr(result, "text_content", None) or "").strip()
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def _convert_office_bytes_to_markdown_sync(
    raw_bytes: bytes,
    ext: str,
    max_chars: int = _CODEX_OFFICE_PREVIEW_MAX_CHARS,
) -> tuple[str, bool]:
    """Convertit des octets Office en Markdown via un fichier temporaire supprimé en finally."""
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp_fp:
            tmp_fp.write(raw_bytes)
            tmp_path = tmp_fp.name
        return _convert_office_to_markdown_sync(tmp_path, max_chars=max_chars)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@router.get("/{chat_id}/office-preview")
async def preview_codex_office_file(
    chat_id: str,
    workspace: str = Query(default="main"),
    path: str = Query(default=""),
    commit: Optional[str] = Query(default=None),
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Convertit un document Office (.docx/.docm/.xlsx/.xlsm/.pptx) en aperçu Markdown."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="read", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()
    commit_ref = (commit or "").strip()

    if not path:
        raise HTTPException(status_code=400, detail=t("echo.be.codex.path_required", lang))

    if commit_ref:
        if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_versioned(ws):
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.codex.workspace_not_versioned", lang, workspace=ws),
            )
        ext = os.path.splitext(path)[1].lower()
        if ext not in CONVERTIBLE_OFFICE_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.codex.office_unsupported_ext", lang),
            )
        try:
            hist = await asyncio.to_thread(
                _read_repo_file_sync, safe_uid, safe_cid, ws, path, commit_ref
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if hist is None:
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.file_or_commit_not_found", lang),
            )
        raw_text = hist.get("content") or ""
        raw_bytes = (
            raw_text
            if isinstance(raw_text, bytes)
            else (
                raw_text.encode("latin-1")
                if hist.get("is_binary")
                else raw_text.encode("utf-8")
            )
        )
        if len(raw_bytes) > _CODEX_OFFICE_PREVIEW_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=t("echo.be.codex.office_too_large", lang, max_mb=25),
            )
        try:
            text, truncated = await asyncio.to_thread(
                _convert_office_bytes_to_markdown_sync, raw_bytes, ext
            )
        except Exception as e:
            log.warning("Office preview failed (%s:%s@%s): %s", ws, path, commit_ref, e)
            raise HTTPException(
                status_code=422,
                detail=t("echo.be.codex.office_preview_failed", lang),
            )
        return JSONResponse(
            content={"markdown": text, "truncated": truncated, "empty": not bool(text)}
        )

    if ws == "files":
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        target_path = _resolve_safe_files_path(safe_uid, files_dir, path, allow_empty=False)
        if not os.path.isfile(target_path):
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.file_not_found_on_disk", lang),
            )

        def _resolve_files_preview_name() -> str:
            by_id, by_basename = _load_session_files_resource_index(safe_uid, safe_cid)
            dname, _ = _resolve_files_display_meta(
                os.path.basename(target_path), by_id, by_basename
            )
            return dname

        display_name = await asyncio.to_thread(_resolve_files_preview_name)
        display_ext = os.path.splitext(display_name)[1].lower()
        target_ext = os.path.splitext(target_path)[1].lower()
        ext = (
            display_ext
            if display_ext in CONVERTIBLE_OFFICE_EXTENSIONS
            else (
                target_ext
                if target_ext in CONVERTIBLE_OFFICE_EXTENSIONS
                else (display_ext or target_ext)
            )
        )
    elif ws in ECHO_CODEX_WORKSPACES:
        def _resolve_repo_preview_path() -> str:
            repo = CodexRepo(user_id=safe_uid, chat_id=safe_cid, workspace=ws)
            _, abs_target = resolve_confined_codex_path(
                repo.repo_path, path, workspace=ws, allow_empty=False
            )
            return abs_target

        try:
            target_path = await asyncio.to_thread(_resolve_repo_preview_path)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if os.path.islink(target_path) or not os.path.isfile(target_path):
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.codex.file_not_found_on_disk", lang),
            )
        ext = os.path.splitext(target_path)[1].lower()
    else:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.invalid_workspace", lang, workspace=ws),
        )

    if ext not in CONVERTIBLE_OFFICE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.office_unsupported_ext", lang),
        )
    if os.path.getsize(target_path) > _CODEX_OFFICE_PREVIEW_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=t("echo.be.codex.office_too_large", lang, max_mb=25),
        )

    def _convert_target_sync() -> tuple[str, bool]:
        if os.path.splitext(target_path)[1].lower() == ext:
            return _convert_office_to_markdown_sync(target_path)
        with open(target_path, "rb") as fp:
            raw_bytes = fp.read()
        return _convert_office_bytes_to_markdown_sync(raw_bytes, ext)

    try:
        text, truncated = await asyncio.to_thread(_convert_target_sync)
    except Exception as e:
        log.warning("Office preview failed (%s:%s): %s", ws, path, e)
        raise HTTPException(
            status_code=422,
            detail=t("echo.be.codex.office_preview_failed", lang),
        )

    return JSONResponse(
        content={"markdown": text, "truncated": truncated, "empty": not bool(text)}
    )


@router.post("/{chat_id}/mkdir")
async def mkdir_codex(
    chat_id: str,
    payload: MkdirPayload,
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Crée un dossier dans un espace de travail Codex inscriptible."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_readonly", lang, workspace=ws),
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Renomme ou déplace un fichier/dossier dans un espace Codex inscriptible."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_readonly", lang, workspace=ws),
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
                detail=t("echo.be.codex.rename_failed", lang),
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Restaure un fichier à un commit historique dans un espace Codex inscriptible."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_readonly", lang, workspace=ws),
        )

    if not is_codex_workspace_versioned(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_not_versioned", lang, workspace=ws),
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
                    detail=t("echo.be.codex.restore_target_not_found", lang),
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Importe un fichier (texte ou binaire) dans un espace Codex inscriptible avec commit Git Dulwich."""
    lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id, user, permission="write", allow_unsaved_owner=True, request=request
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_readonly", lang, workspace=ws),
        )

    raw_filename = os.path.basename((file.filename or "").replace("\\", "/").strip())
    if not raw_filename or raw_filename in (".", ".."):
        raise HTTPException(status_code=400, detail=t("echo.be.codex.invalid_filename", lang))

    clean_dir = (path or "").replace("\\", "/").strip("/")
    target_rel_path = f"{clean_dir}/{raw_filename}" if clean_dir else raw_filename
    parts = [p for p in target_rel_path.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=400, detail=t("echo.be.codex.invalid_target_path", lang))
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
    request: Request = None,
    user=Depends(get_verified_user),
):
    """Exécute une édition LLM one-shot sur un fichier Codex (sans commit automatique)."""
    ui_lang = resolve_api_lang(request, user)
    _owner_uid, safe_uid, _chat = await _resolve_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    safe_cid = sanitize_echo_id(chat_id)
    ws = (payload.workspace or "main").strip()

    if ws not in ECHO_CODEX_WORKSPACES or not is_codex_workspace_generic_writable(ws):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.codex.workspace_readonly", ui_lang, workspace=ws),
        )

    clean_path = payload.path.strip().lstrip("/\\")
    parts = [p for p in clean_path.replace("\\", "/").split("/") if p]
    if not clean_path or not parts or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=400, detail=t("echo.be.codex.invalid_file_path", ui_lang))

    raw_instruction = (payload.instruction or "").strip()
    if payload.quick_action:
        qa_key = payload.quick_action.strip()
        if qa_key not in CODEX_QUICK_ACTIONS:
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.codex.unknown_quick_action", ui_lang, action=qa_key),
            )
        qa_text = CODEX_QUICK_ACTIONS[qa_key]
        effective_instruction = f"{qa_text}\n\n{raw_instruction}" if raw_instruction else qa_text
    else:
        effective_instruction = raw_instruction

    if not effective_instruction:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.instruction_or_action_required", ui_lang),
        )

    target_model = (payload.model or "MODEL_APOLLO").strip() or "MODEL_APOLLO"
    if target_model not in _ALLOWED_AI_EDIT_MODELS or target_model not in ECHO_MODELS_REGISTRY:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.codex.unauthorized_ai_model", ui_lang, model=target_model),
        )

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

    data, model_key, _reason = await dispatch_tool_cascade(
        user_id=safe_uid,
        target_model_key=target_model,
        payload=payload_llm,
        chat_id=safe_cid,
        timeout=ECHO_CODEX_EDIT_TIMEOUT,
        lane=LANE_INTERACTIVE,
        override_thinking="medium",
        include_thoughts=False,
    )

    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail=t("echo.be.codex.ai_edit_no_result", ui_lang))

    candidates = data.get("candidates", [])
    if not candidates or not candidates[0].get("content"):
        raise HTTPException(status_code=502, detail=t("echo.be.codex.ai_edit_invalid_response", ui_lang))

    parts_llm = candidates[0]["content"].get("parts", [])
    text_parts = [p.get("text", "") for p in parts_llm if not p.get("thought")]
    modified_content = "".join(text_parts).strip()

    if modified_content.startswith("```"):
        lines = modified_content.split("\n")
        if len(lines) >= 3 and lines[-1].strip() == "```":
            modified_content = "\n".join(lines[1:-1])

    if not modified_content:
        raise HTTPException(status_code=502, detail=t("echo.be.codex.ai_edit_empty_content", ui_lang))

    return JSONResponse(
        content={
            "status": "ok",
            "modified_content": modified_content,
            "model_used": model_key or target_model,
            "path": clean_path,
            "workspace": ws,
        }
    )
