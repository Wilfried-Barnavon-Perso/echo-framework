# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO MCP BROKER - STAGE FILES
VERSION : 6.43.4.1
AUTEUR : Wilfried BARNAVON & ECHO Team
DATE MAJ : 2026-12-10
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.43.4.1: Module pur de staging éphémère de fichiers MCP (stream, Base64/UTF-8, garde disque et purge 3 couches).

import asyncio
import base64
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path
from typing import Any, AsyncIterator, Optional

_ECHO_LIBS_PATHS = (
    "/app/echo_libs",
    str(Path(__file__).resolve().parents[2] / "14-owui-libs"),
)
for _lib_path in _ECHO_LIBS_PATHS:
    if os.path.isdir(_lib_path) and _lib_path not in sys.path:
        sys.path.insert(0, _lib_path)

try:
    from echo_constants import (
        MCP_STAGE_CHUNK_BYTES,
        MCP_STAGE_MAX_FILE_BYTES,
        MCP_STAGE_MIN_FREE_DISK_BYTES,
        MCP_INLINE_MAX_FILE_BYTES,
        MCP_STAGE_TTL_SEC,
        MCP_STAGE_TICKET_PREFIX,
    )
except ImportError:
    for _lib_path in _ECHO_LIBS_PATHS:
        if _lib_path not in sys.path:
            sys.path.insert(0, _lib_path)
    from echo_constants import (
        MCP_STAGE_CHUNK_BYTES,
        MCP_STAGE_MAX_FILE_BYTES,
        MCP_STAGE_MIN_FREE_DISK_BYTES,
        MCP_INLINE_MAX_FILE_BYTES,
        MCP_STAGE_TTL_SEC,
        MCP_STAGE_TICKET_PREFIX,
    )

__all__ = [
    "MCP_STAGE_CHUNK_BYTES",
    "MCP_STAGE_MAX_FILE_BYTES",
    "MCP_STAGE_MIN_FREE_DISK_BYTES",
    "MCP_INLINE_MAX_FILE_BYTES",
    "MCP_STAGE_TTL_SEC",
    "MCP_STAGE_TICKET_PREFIX",
    "MCP_STAGE_ROOT",
    "get_user_stage_root",
    "reset_stage_root",
    "sweep_expired_stage_dirs",
    "cleanup_stage_ticket",
    "stage_file_stream",
    "resolve_stage_tickets_in_args",
]

MCP_STAGE_ROOT = os.environ.get("ECHO_MCP_STAGE_DIR", "/tmp/echo_mcp_stage")

_TICKET_RE = re.compile(r"^[a-f0-9]{16,32}$")
_BASE64_CHUNK_BYTES = 196608  # 3 * 65536 : multiple exact de 3 octets (sans padding intermédiaire)


def _get_stage_root() -> str:
    """Retourne le répertoire racine de staging actif (avec surcharge dynamique via env)."""
    return os.environ.get("ECHO_MCP_STAGE_DIR") or MCP_STAGE_ROOT


def _sanitize_segment(raw: str) -> str:
    """Assainit un segment de chemin utilisateur."""
    return re.sub(r"[^a-zA-Z0-9._-]", "_", (raw or "").strip()) or "anonymous"


def _sanitize_filename(filename: str) -> str:
    """Assainit un nom de fichier en conservant uniquement son basename sûr."""
    normalized = (filename or "").replace("\\", "/")
    base = os.path.basename(normalized)
    cleaned = re.sub(r"[^\w.\- ]", "_", base).strip()
    if cleaned in ("", ".", ".."):
        return "file.bin"
    return cleaned


def _is_confined_child(parent_dir: str, child_path: str) -> bool:
    """Vérifie par résolution canonique que child_path est strictement inclus sous parent_dir."""
    real_parent = os.path.realpath(parent_dir)
    real_child = os.path.realpath(child_path)
    try:
        return os.path.commonpath([real_parent, real_child]) == real_parent and real_child != real_parent
    except ValueError:
        return False


def get_user_stage_root(user_id: str, create: bool = True) -> str:
    """Retourne (et crée optionnellement) le répertoire de staging isolé d'un utilisateur."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("Identifiant utilisateur requis pour le staging MCP.")
    safe_uid = _sanitize_segment(user_id)
    if safe_uid in ("anonymous", ".", ".."):
        raise ValueError("Identifiant utilisateur invalide pour le staging MCP.")
    user_root = os.path.join(_get_stage_root(), safe_uid)
    if create:
        os.makedirs(user_root, exist_ok=True)
    return user_root


def reset_stage_root() -> None:
    """Purge intégralement puis recrée la racine de staging éphémère."""
    root = _get_stage_root()
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, exist_ok=True)


def sweep_expired_stage_dirs(now: Optional[float] = None, ttl_sec: Optional[int] = None) -> int:
    """Purge les tickets expirés (> ttl_sec) et supprime les dossiers utilisateurs devenus vides."""
    root = _get_stage_root()
    if not os.path.isdir(root):
        return 0
    ref_now = time.time() if now is None else float(now)
    eff_ttl = MCP_STAGE_TTL_SEC if ttl_sec is None else int(ttl_sec)
    purged = 0

    try:
        user_entries = list(os.scandir(root))
    except OSError:
        return 0

    for u_entry in user_entries:
        try:
            if not u_entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue

        uid_dir = u_entry.path
        try:
            ticket_entries = list(os.scandir(uid_dir))
        except OSError:
            continue

        for t_entry in ticket_entries:
            try:
                if not t_entry.is_dir(follow_symlinks=False):
                    continue
                st = t_entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if (ref_now - st.st_mtime) > eff_ttl:
                shutil.rmtree(t_entry.path, ignore_errors=True)
                purged += 1

        try:
            if not os.listdir(uid_dir):
                os.rmdir(uid_dir)
        except OSError:
            pass

    return purged


def cleanup_stage_ticket(user_id: str, ticket_id: str) -> bool:
    """Supprime un ticket de staging confiné à l'utilisateur s'il existe."""
    user_root = get_user_stage_root(user_id, create=False)
    if not isinstance(ticket_id, str) or not _TICKET_RE.match(ticket_id):
        return False
    ticket_dir = os.path.join(user_root, ticket_id)
    if not _is_confined_child(user_root, ticket_dir):
        return False
    if not os.path.exists(ticket_dir):
        return False
    shutil.rmtree(ticket_dir, ignore_errors=True)
    return not os.path.exists(ticket_dir)


async def stage_file_stream(
    user_id: str,
    byte_stream: AsyncIterator[bytes],
    filename: str,
    total_size: int,
) -> dict:
    """Écrit un flux binaire asynchrone dans un ticket éphémère après contrôle disque et taille."""
    if not isinstance(total_size, int) or isinstance(total_size, bool) or total_size < 0 or total_size > MCP_STAGE_MAX_FILE_BYTES:
        raise ValueError(
            f"Taille de fichier invalide ({total_size} octets) ; maximum autorisé : {MCP_STAGE_MAX_FILE_BYTES} octets."
        )

    user_root = get_user_stage_root(user_id, create=True)
    free_bytes = shutil.disk_usage(user_root).free
    if free_bytes - total_size < MCP_STAGE_MIN_FREE_DISK_BYTES:
        raise ValueError(
            f"Espace disque insuffisant pour le staging MCP (libre={free_bytes}, requis={total_size + MCP_STAGE_MIN_FREE_DISK_BYTES})."
        )

    ticket_id = secrets.token_hex(12)
    ticket_dir = os.path.join(user_root, ticket_id)
    os.makedirs(ticket_dir, exist_ok=False)
    clean_name = _sanitize_filename(filename)
    target_path = os.path.join(ticket_dir, clean_name)

    written = 0
    try:
        with open(target_path, "wb") as fh:
            async for chunk in byte_stream:
                if not chunk:
                    continue
                written += len(chunk)
                if written > MCP_STAGE_MAX_FILE_BYTES:
                    raise ValueError(
                        f"Le flux dépasse la taille maximale autorisée ({MCP_STAGE_MAX_FILE_BYTES} octets)."
                    )
                await asyncio.to_thread(fh.write, chunk)
    except BaseException:
        shutil.rmtree(ticket_dir, ignore_errors=True)
        raise

    return {
        "status": "ok",
        "ticket": ticket_id,
        "filename": clean_name,
        "size": written,
    }


def _locate_staged_file(user_id: str, ticket_id: str) -> str:
    """Localise et valide l'unique fichier régulier (non symlink) d'un ticket utilisateur."""
    user_root = get_user_stage_root(user_id, create=False)
    if not isinstance(ticket_id, str) or not _TICKET_RE.match(ticket_id):
        raise ValueError(f"Ticket de staging invalide : {ticket_id!r}")

    ticket_dir = os.path.join(user_root, ticket_id)
    if os.path.islink(ticket_dir) or not os.path.isdir(ticket_dir):
        raise ValueError(f"Ticket de staging introuvable : {ticket_id}")
    if not _is_confined_child(user_root, ticket_dir):
        raise ValueError(f"Accès hors périmètre refusé pour le ticket : {ticket_id}")

    regular_files = []
    for entry in os.scandir(ticket_dir):
        if entry.is_file(follow_symlinks=False):
            regular_files.append(entry.path)

    if len(regular_files) != 1:
        raise ValueError(f"Ticket de staging invalide (fichiers trouvés={len(regular_files)}) : {ticket_id}")

    file_path = regular_files[0]
    if not _is_confined_child(ticket_dir, file_path):
        raise ValueError(f"Fichier hors confinement dans le ticket : {ticket_id}")
    return file_path


def _encode_file_base64_chunked(file_path: str) -> str:
    """Encode un fichier en Base64 par blocs alignés après contrôle de la limite inline."""
    file_size = os.path.getsize(file_path)
    if file_size > MCP_INLINE_MAX_FILE_BYTES:
        raise ValueError(
            f"Fichier trop volumineux pour encodage Base64 inline ({file_size} > {MCP_INLINE_MAX_FILE_BYTES} octets)."
        )
    parts = []
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(_BASE64_CHUNK_BYTES)
            if not chunk:
                break
            parts.append(base64.b64encode(chunk).decode("ascii"))
    return "".join(parts)


def _read_file_text_strict(file_path: str) -> str:
    """Lit un fichier en UTF-8 strict après contrôle de la limite inline."""
    file_size = os.path.getsize(file_path)
    if file_size > MCP_INLINE_MAX_FILE_BYTES:
        raise ValueError(
            f"Fichier trop volumineux pour lecture texte inline ({file_size} > {MCP_INLINE_MAX_FILE_BYTES} octets)."
        )
    try:
        with open(file_path, "r", encoding="utf-8", errors="strict") as fh:
            return fh.read()
    except UnicodeDecodeError as exc:
        raise ValueError(f"Le fichier stagé n'est pas un texte UTF-8 valide : {exc}") from exc


def resolve_stage_tickets_in_args(
    user_id: str,
    arguments: Any,
    allow_local_path: bool = True,
) -> tuple[Any, list[str]]:
    """Résout récursivement les tickets echo-stage://<mode>:<ticket_id> dans les arguments MCP."""
    consumed_tickets: list[str] = []
    seen_tickets: set[str] = set()

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, str) and node.startswith(MCP_STAGE_TICKET_PREFIX):
            spec = node[len(MCP_STAGE_TICKET_PREFIX):]
            if ":" not in spec:
                raise ValueError(f"Référence de staging malformée : {node!r}")
            mode, ticket_id = spec.split(":", 1)
            if mode not in ("path", "b64", "text"):
                raise ValueError(f"Mode de résolution staging non supporté : {mode!r}")

            file_path = _locate_staged_file(user_id, ticket_id)
            if mode == "path":
                if not allow_local_path:
                    raise ValueError(
                        "Le passage par chemin local (echo-file://) n'est pas supporté pour ce serveur MCP distant. "
                        "Utiliser echo-file-b64:// ou echo-file-text://."
                    )
                resolved_val: Any = file_path
            elif mode == "b64":
                resolved_val = _encode_file_base64_chunked(file_path)
            else:
                resolved_val = _read_file_text_strict(file_path)

            if ticket_id not in seen_tickets:
                seen_tickets.add(ticket_id)
                consumed_tickets.append(ticket_id)
            return resolved_val
        return node

    resolved_args = _walk(arguments)
    return resolved_args, consumed_tickets
