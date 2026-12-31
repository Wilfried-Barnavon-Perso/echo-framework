# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Workspace Domain Service
author: Wilfried BARNAVON
version: 7.0.0.1
description: Validation d'avatars outils, RPC JSON-RPC MCP Apps (httpx), aperçu bureautique, découpe audio ffmpeg et fast-track tasks (Étage 2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du service domaine workspace_service.py sans mcp, pydub ni SQL brut.

from __future__ import annotations

import asyncio
import csv
import io
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import httpx
from echo_host_store import HostAccessGrants, HostConfig, HostFiles, HostTools
from fastapi import HTTPException, Request, status

from echo_server.constants import ERROR_MESSAGES, PROFILE_IMAGE_ALLOWED_MIME_TYPES
from echo_server.echo.runtime import ensure_echo_sys_path

__all__ = [
    "OFFICE_PREVIEW_EXTENSIONS",
    "OFFICE_PREVIEW_MAX_BYTES",
    "OFFICE_PREVIEW_MAX_CHARS",
    "AUDIO_FAST_PATH_MAX_BYTES",
    "verify_profile_image_url",
    "invoke_mcp_app_rpc",
    "render_office_preview",
    "split_audio_with_ffmpeg",
    "run_fast_track_completion",
]

OFFICE_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".csv", ".tsv", ".ods", ".xlsx", ".xls", ".docx", ".pptx"})
OFFICE_PREVIEW_MAX_BYTES = 10 * 1024 * 1024
OFFICE_PREVIEW_MAX_CHARS = 200_000
AUDIO_FAST_PATH_MAX_BYTES = 14 * 1024 * 1024
_FILE_API_PREFIX = "/api/v1/files/"


async def verify_profile_image_url(
    meta: Any,
    user: Any,
    previous: Any = None,
) -> None:
    """Valide l'accès et le type MIME d'une image de profil hébergée sous /api/v1/files/{id}."""
    url = meta.get("profile_image_url") if isinstance(meta, dict) else getattr(meta, "profile_image_url", None)
    if not isinstance(url, str) or not url.startswith(_FILE_API_PREFIX):
        return
    prev_url = (
        previous.get("profile_image_url")
        if isinstance(previous, dict)
        else getattr(previous, "profile_image_url", None)
        if previous is not None
        else None
    )
    if prev_url == url:
        return

    file_id = url[len(_FILE_API_PREFIX):].split("/", 1)[0].split("?", 1)[0].strip()
    if not file_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid profile image URL.")
    file_rec = await HostFiles.get_file_by_id(file_id)
    if file_rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)

    owner_id = str(getattr(file_rec, "user_id", "") or "")
    uid = str(getattr(user, "id", "") or "")
    is_admin = getattr(user, "role", None) == "admin"
    if not (is_admin or owner_id == uid or await HostAccessGrants.has_access(uid, "file", file_id, "read")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    file_meta = getattr(file_rec, "meta", None) or {}
    content_type = str(file_meta.get("content_type") or "").split(";", 1)[0].strip().lower()
    if content_type not in PROFILE_IMAGE_ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported profile image MIME type.",
        )


def _resolve_mcp_server_url(tool_id: str, valves: dict[str, Any] | None) -> str:
    if isinstance(valves, dict):
        for key in ("mcp_url", "server_url", "endpoint_url", "url"):
            val = valves.get(key)
            if isinstance(val, str) and val.startswith(("http://", "https://")):
                return val
    return ""


async def invoke_mcp_app_rpc(
    tool_id: str,
    payload: dict[str, Any],
    user: Any,
) -> dict[str, Any]:
    """Envoie un appel JSON-RPC 2.0 MCP App via httpx pur (zéro SDK mcp)."""
    tool_rec = await HostTools.get_tool_by_id(tool_id)
    server_url = ""
    if tool_rec is not None:
        valves = await HostTools.get_tool_valves_by_id(tool_id)
        server_url = _resolve_mcp_server_url(tool_id, valves)
    if not server_url:
        servers = await HostConfig.get("tool_server.connections", []) or []
        server_key = tool_id.removeprefix("server:mcp:")
        for entry in servers:
            if isinstance(entry, dict) and str(entry.get("id") or "") == server_key:
                candidate = str(entry.get("url") or "")
                if candidate.startswith(("http://", "https://")):
                    server_url = candidate
                    break
    if not server_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP app endpoint not found.")

    method = str(payload.get("method") or "")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    if not method:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing RPC method.")

    rpc_body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    headers = {"Content-Type": "application/json", "X-Echo-User-Id": str(getattr(user, "id", ""))}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(server_url, json=rpc_body, headers=headers)
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="MCP app request timed out.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="MCP app request failed.") from exc

    if resp.status_code >= 400:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"MCP app returned HTTP {resp.status_code}.")
    try:
        data = resp.json()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Invalid JSON from MCP app.") from exc
    if isinstance(data, dict) and "result" in data:
        res = data["result"]
        return res if isinstance(res, dict) else {"result": res}
    return data if isinstance(data, dict) else {"result": data}


def _csv_to_markdown(file_path: Path, delimiter: str = ",") -> str:
    rows: list[list[str]] = []
    with open(file_path, "r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        for idx, row in enumerate(reader):
            if idx >= 500:
                break
            rows.append([cell.replace("|", "\\|").replace("\n", " ") for cell in row])
    if not rows:
        return ""
    header = rows[0]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for row in rows[1:]:
        padded = row + [""] * max(0, len(header) - len(row))
        lines.append("| " + " | ".join(padded[: len(header)]) + " |")
    return "\n".join(lines)


def _ods_to_markdown(file_path: Path) -> str:
    ns = {"table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0", "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}
    parts: list[str] = []
    with zipfile.ZipFile(file_path, "r") as zf:
        root = ET.fromstring(zf.read("content.xml"))
    for sheet in root.findall(".//table:table", ns):
        name = sheet.attrib.get(f"{{{ns['table']}}}name", "Sheet")
        rows: list[list[str]] = []
        for tr in sheet.findall("table:table-row", ns)[:200]:
            vals: list[str] = []
            for tc in tr.findall("table:table-cell", ns):
                txt = "".join(tc.itertext()).strip().replace("|", "\\|").replace("\n", " ")
                vals.append(txt)
            if any(vals):
                rows.append(vals)
        if not rows:
            continue
        width = max(len(r) for r in rows)
        norm = [r + [""] * (width - len(r)) for r in rows]
        parts.append(f"## {name}\n")
        parts.append("| " + " | ".join(norm[0]) + " |")
        parts.append("| " + " | ".join("---" for _ in range(width)) + " |")
        for r in norm[1:]:
            parts.append("| " + " | ".join(r) + " |")
    return "\n".join(parts)


def _render_office_sync(file_path: Path, ext: str) -> tuple[str, bool]:
    text = ""
    if ext in {".csv", ".tsv"}:
        text = _csv_to_markdown(file_path, delimiter="\t" if ext == ".tsv" else ",")
    elif ext == ".ods":
        text = _ods_to_markdown(file_path)
    else:
        try:
            from markitdown import MarkItDown  # type: ignore

            res = MarkItDown().convert(str(file_path))
            text = str(getattr(res, "text_content", "") or "")
        except ImportError:
            text = _csv_to_markdown(file_path) if ext in {".csv", ".tsv"} else ""
    if len(text) > OFFICE_PREVIEW_MAX_CHARS:
        return text[:OFFICE_PREVIEW_MAX_CHARS], True
    return text, False


async def render_office_preview(file_path: str | Path, mime: str = "") -> dict[str, Any]:
    """Convertit un document bureautique en Markdown avec limite de taille HTTP 413."""
    path = Path(file_path)
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    if path.stat().st_size > OFFICE_PREVIEW_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds maximum preview size.",
        )
    ext = path.suffix.lower()
    if ext not in OFFICE_PREVIEW_EXTENSIONS and "csv" in (mime or "").lower():
        ext = ".csv"
    if ext not in OFFICE_PREVIEW_EXTENSIONS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported office format for preview.")
    markdown_text, truncated = await asyncio.to_thread(_render_office_sync, path, ext)
    return {"markdown": markdown_text, "truncated": truncated}


def _split_audio_sync(src_path: str, chunk_sec: int) -> list[str]:
    out_dir = tempfile.mkdtemp(prefix="echo_audio_chunks_")
    pattern = os.path.join(out_dir, "chunk_%03d.mp3")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        src_path,
        "-f",
        "segment",
        "-segment_time",
        str(max(10, int(chunk_sec))),
        "-c",
        "copy",
        pattern,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg split failed: {(proc.stderr or '')[:300]}")
    chunks = sorted(
        os.path.join(out_dir, name)
        for name in os.listdir(out_dir)
        if name.startswith("chunk_") and name.endswith(".mp3")
    )
    return chunks or [src_path]


async def split_audio_with_ffmpeg(path: str, chunk_sec: int = 300) -> list[str]:
    """Découpe un fichier audio volumineux (> 14 MiB) via ffmpeg subprocess sans pydub."""
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    if os.path.getsize(path) <= AUDIO_FAST_PATH_MAX_BYTES:
        return [path]
    try:
        return await asyncio.to_thread(_split_audio_sync, path, chunk_sec)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Audio chunking failed: {exc}",
        ) from exc


def _extract_prompt_from_form(kind: str, form_data: dict[str, Any]) -> str:
    messages = form_data.get("messages")
    if isinstance(messages, list) and messages:
        rendered = []
        for m in messages[-12:]:
            if isinstance(m, dict):
                rendered.append(f"{m.get('role', 'user')}: {m.get('content', '')}")
        if rendered:
            return f"Task={kind}\n" + "\n".join(rendered)
    for key in ("prompt", "text", "content"):
        val = form_data.get(key)
        if isinstance(val, str) and val.strip():
            return f"Task={kind}\n{val}"
    buf = io.StringIO()
    buf.write(f"Task={kind}")
    return buf.getvalue()


async def run_fast_track_completion(
    kind: str,
    form_data: dict[str, Any],
    user: Any,
    request: Request,
) -> dict[str, Any]:
    """Délègue les tâches auxiliaires (title, tags, follow_up, etc.) à echo_turn_engine.run_fast_track_task."""
    ensure_echo_sys_path()
    from echo_turn_engine import run_fast_track_task

    state = getattr(getattr(request, "app", None), "state", None)
    functions = getattr(state, "FUNCTIONS", None) if state is not None else None
    pipe_instance = None
    if isinstance(functions, dict):
        pipe_instance = functions.get("echo_orchestrator") or next(iter(functions.values()), None)
    if pipe_instance is None:
        return {"choices": [{"message": {"role": "assistant", "content": ""}}], "task": kind}

    prompt_text = _extract_prompt_from_form(kind, form_data)
    model_id = str(form_data.get("model") or "echo_orchestrator")
    user_payload = {
        "id": str(getattr(user, "id", "")),
        "name": getattr(user, "name", ""),
        "role": getattr(user, "role", "user"),
        "email": getattr(user, "email", ""),
    }
    output = await run_fast_track_task(
        pipe_instance,
        kind,
        prompt_text,
        user=user_payload,
        metadata={"chat_id": form_data.get("chat_id"), "task": kind},
        model_id=model_id,
        request=request,
    )
    return {
        "choices": [{"message": {"role": "assistant", "content": output}}],
        "task": kind,
    }
