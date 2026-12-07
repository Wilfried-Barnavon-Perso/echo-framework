# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Unified Vault Storage Provider
author: Wilfried BARNAVON
version: 6.37.0.1
description: Écriture directe des uploads dans /users/{uid}/files/{filename} (avec lien symbolique
             dans /users/{uid}/chats/{cid}/files/{filename} si chat_id) et indexation dans echo_resources.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Localisation i18n du message d'erreur répertoire dans unlink_file_from_chat(..., lang=None).  # noqa: E501
# 6.32.2.1: Factorisation SSOT suppression fichiers mono-utilisateur (_purge_file_entries_in_dir, _cleanup_session_file_state, record_removal_aec), refonte delete_file (compagnons _converted.md, garde codex/, Qdrant sélectif) et orchestrateur finalize_file_deletion.  # noqa: E501
# 6.26.10.1: _create_vault_symlink strict, link_existing_file_to_chat, unlink_file_from_chat et helper _purge_file_rag_points(..., chat_id=...).  # noqa: E501
# 6.18.23.1: Inversion du stockage vers /users/{uid}/files/{filename} (maître physique), symlink de session /users/{uid}/chats/{cid}/files/{filename} -> primary_path et suppression de toute écriture/symlink dans UPLOAD_DIR.
# 6.7.16.1: Nettoyage multi-sessions (chats/*/session.db existants) et suppression des points Qdrant (source_id) dans EchoStorageProvider.delete_file.

from __future__ import annotations

import asyncio
import codecs
import errno
import hashlib
import logging
import mimetypes
import os
import shutil
import uuid
from typing import TYPE_CHECKING, Any, BinaryIO, Dict, Optional, Tuple

import python_multipart as multipart
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from starlette.datastructures import FormData, Headers
from starlette.formparsers import MultiPartException, MultiPartParser, _user_safe_decode

try:
    from fastapi import UploadFile
except ImportError:
    from starlette.datastructures import UploadFile

from open_webui.config import UPLOAD_DIR
from open_webui.constants import ERROR_MESSAGES
from open_webui.echo.identity_bridge import ensure_user_identity_db
from open_webui.echo.runtime import ensure_echo_sys_path

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

log = logging.getLogger(__name__)


def _create_vault_symlink(src_path: str, dst_path: str) -> None:
    """Crée strictement un lien symbolique dst_path -> src_path (aucune copie de repli)."""
    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        return
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    if os.path.islink(dst_path):
        if os.path.exists(dst_path) and os.path.realpath(dst_path) == os.path.realpath(src_path):
            return
        os.unlink(dst_path)
    elif os.path.exists(dst_path):
        return
    os.symlink(src_path, dst_path)


def _infer_resource_type(mime: str) -> str:
    m = (mime or "").lower()
    if m.startswith(("image/", "audio/", "video/")) or m == "application/pdf":
        return "media"
    return "binary"


def _unlink_silent(path: str) -> None:
    """Supprime un fichier ou lien symbolique sans propager d'erreur OS."""
    try:
        if path and (os.path.islink(path) or os.path.isfile(path)):
            os.unlink(path)
    except OSError:
        pass


def _purge_file_entries_in_dir(
    directory: str, file_id: str = "", primary_basename: str = ""
) -> list[str]:
    """Supprime les entrées et compagnons (_converted.md, préfixe file_id) d'un dossier."""
    if not directory or not os.path.isdir(directory):
        return []

    deleted: list[str] = []

    def _remove_name(name: str) -> None:
        if not name:
            return
        full_path = os.path.join(directory, name)
        if os.path.lexists(full_path) and (
            os.path.islink(full_path) or os.path.isfile(full_path)
        ):
            _unlink_silent(full_path)
            if name not in deleted:
                deleted.append(name)

    if primary_basename:
        _remove_name(primary_basename)
        if not primary_basename.endswith("_converted.md"):
            _remove_name(os.path.splitext(primary_basename)[0] + "_converted.md")

    if file_id:
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if not (
                        entry.name.startswith(f"{file_id}_")
                        or entry.name.startswith(f"{file_id}.")
                    ):
                        continue
                    if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                        _unlink_silent(entry.path)
                        if entry.name not in deleted:
                            deleted.append(entry.name)
        except OSError:
            pass

    return deleted


def _cleanup_session_file_state(
    safe_uid: str,
    safe_cid: str,
    file_id: str,
    primary_basename: str = "",
    files_dir: str | None = None,
) -> Dict[str, Any] | None:
    """Nettoie les fichiers d'une session et l'entrée echo_resources sauf si codex/."""
    ensure_echo_sys_path()
    from echo_constants import CODEX_DIR_NAME
    from echo_paths import get_echo_db_path, get_echo_session_path
    from echo_state_manager import EchoStateManager

    target_dir = files_dir or get_echo_session_path(safe_uid, safe_cid, "files")
    deleted_files = _purge_file_entries_in_dir(
        target_dir, file_id=file_id, primary_basename=primary_basename
    )
    session_db_path = get_echo_db_path(safe_uid, safe_cid)

    res: Dict[str, Any] | None = None
    sm_session: Any = None
    if file_id and os.path.isfile(session_db_path):
        try:
            sm_session = EchoStateManager(user_id=safe_uid, chat_id=safe_cid)
            res = sm_session.get_resource(file_id)
        except Exception:
            res = None
            sm_session = None

    if not deleted_files and res is None:
        return None

    res_type = (res.get("resource_type") if res else None) or "binary"
    res_name = (res.get("name") if res else None) or ""
    storage_path = str((res.get("storage_path") if res else "") or "")
    preserved_in_codex = bool(
        res is not None and storage_path.startswith(f"{CODEX_DIR_NAME}/")
    )

    if res is not None and not preserved_in_codex and sm_session is not None:
        try:
            sm_session.delete_resource(file_id)
        except Exception:
            pass

    return {
        "chat_id": safe_cid,
        "file_id": file_id,
        "deleted": deleted_files,
        "resource_type": res_type,
        "name": res_name,
        "preserved_in_codex": preserved_in_codex,
        "should_purge_qdrant": not preserved_in_codex,
    }


def _purge_file_rag_points(
    user_id: str, file_id: str, chat_id: str | None = None
) -> None:
    """Purge de manière synchrone les vecteurs Qdrant associés à un fichier."""
    try:
        try:
            from echo_gemini_client import EchoGeminiClient
        except ImportError:
            EchoGeminiClient = None

        if EchoGeminiClient is not None and hasattr(
            EchoGeminiClient, "delete_file_rag_points_sync"
        ):
            EchoGeminiClient.delete_file_rag_points_sync(
                user_id, file_id, chat_id=chat_id
            )
        else:
            import httpx
            from echo_constants import COLLECTION_SESSION_RAG, ECHO_QDRANT_URL

            must = [
                {"key": "user_id", "match": {"value": user_id}},
                {"key": "source_id", "match": {"value": file_id}},
            ]
            if chat_id:
                must.append({"key": "chat_id", "match": {"value": chat_id}})
            httpx.post(
                f"{ECHO_QDRANT_URL.rstrip('/')}/collections/"
                f"{COLLECTION_SESSION_RAG}/points/delete?wait=true",
                json={"filter": {"must": must}},
                timeout=5.0,
            )
    except Exception:
        pass


def _resolve_vault_context(
    filename: str, tags: Dict[str, str]
) -> Dict[str, Any]:
    """Résout le contexte et les chemins Vault pour un upload ECHO."""
    ensure_echo_sys_path()
    from echo_paths import (
        get_echo_db_path,
        get_echo_global_path,
        get_echo_session_path,
        sanitize_echo_id,
    )

    safe_tags = tags or {}
    raw_uid = safe_tags.get("OpenWebUI-User-Id") or ""
    raw_cid = safe_tags.get("Echo-Chat-Id") or ""
    raw_mid = safe_tags.get("Echo-Message-Id") or None
    file_id = (
        safe_tags.get("OpenWebUI-File-Id") or filename.split("_", 1)[0]
    )
    orig_name = safe_tags.get("Echo-Original-Name") or (
        filename.split("_", 1)[1] if "_" in filename else filename
    )
    mime = (
        safe_tags.get("Echo-Mime-Type")
        or mimetypes.guess_type(orig_name)[0]
        or "application/octet-stream"
    )

    if not raw_uid:
        fallback_dir = get_echo_global_path("system", "files")
        os.makedirs(fallback_dir, exist_ok=True)
        fallback_path = os.path.join(fallback_dir, filename)
        return {
            "raw_uid": "",
            "safe_uid": "",
            "raw_cid": "",
            "safe_cid": "",
            "raw_mid": raw_mid,
            "file_id": file_id,
            "orig_name": orig_name,
            "mime": mime,
            "primary_path": fallback_path,
            "global_file_path": None,
            "chat_file_path": None,
            "session_db_path": None,
        }

    safe_uid = sanitize_echo_id(raw_uid)
    ensure_user_identity_db(
        safe_uid,
        email=safe_tags.get("OpenWebUI-User-Email", ""),
        name=safe_tags.get("OpenWebUI-User-Name", ""),
    )

    global_files_dir = get_echo_global_path(safe_uid, "files")
    os.makedirs(global_files_dir, exist_ok=True)
    global_file_path = os.path.join(global_files_dir, filename)
    primary_path = global_file_path

    if raw_cid:
        safe_cid = sanitize_echo_id(raw_cid)
        session_files_dir = get_echo_session_path(
            safe_uid, safe_cid, "files"
        )
        os.makedirs(session_files_dir, exist_ok=True)
        chat_file_path = os.path.join(session_files_dir, filename)
        session_db_path = get_echo_db_path(safe_uid, safe_cid)
    else:
        safe_cid = ""
        chat_file_path = None
        session_db_path = None

    return {
        "raw_uid": raw_uid,
        "safe_uid": safe_uid,
        "raw_cid": raw_cid,
        "safe_cid": safe_cid,
        "raw_mid": raw_mid,
        "file_id": file_id,
        "orig_name": orig_name,
        "mime": mime,
        "primary_path": primary_path,
        "global_file_path": global_file_path,
        "chat_file_path": chat_file_path,
        "session_db_path": session_db_path,
    }


def _finalize_vault_mirrors_and_index(ctx: Dict[str, Any]) -> None:
    """Crée les miroirs et indexe la ressource dans session/identity DB."""
    if not ctx.get("raw_uid"):
        return

    ensure_echo_sys_path()
    from echo_constants import FILE_INGESTION_STATUS
    from echo_db_schema import DB_KIND_SESSION, ensure_db
    from echo_state_manager import EchoStateManager

    pending_status = FILE_INGESTION_STATUS.get(
        "PENDING_INGESTION", "pending_ingestion"
    )
    res_type = _infer_resource_type(ctx["mime"])
    primary_path = ctx["primary_path"]

    if ctx.get("raw_cid"):
        _create_vault_symlink(primary_path, ctx["chat_file_path"])

        ensure_db(ctx["session_db_path"], DB_KIND_SESSION)
        sm_session = EchoStateManager(
            user_id=ctx["safe_uid"], chat_id=ctx["safe_cid"]
        )
        sm_session.save_resource(
            id=ctx["file_id"],
            name=ctx["orig_name"],
            resource_type=res_type,
            status=pending_status,
            mime=ctx["mime"],
            storage_path=ctx["chat_file_path"],
            message_id=ctx["raw_mid"],
        )

    # Indexation systématique dans le registre global (identity.db)
    try:
        sm_global = EchoStateManager(user_id=ctx["safe_uid"], chat_id=None)
        sm_global.save_resource(
            id=ctx["file_id"],
            name=ctx["orig_name"],
            resource_type=res_type,
            status=pending_status,
            mime=ctx["mime"],
            storage_path=primary_path,
            message_id=ctx["raw_mid"],
        )
    except Exception as exc:
        log.warning(
            "[ECHO-STORAGE] Indexation echo_resources global ignorée (%s): %s",
            ctx["file_id"],
            exc,
        )


def get_echo_staging_dir() -> str:
    """Retourne et crée le répertoire de staging multipart sur le volume persistant."""
    tmp_dir = os.environ.get("TMPDIR", "").strip()
    if tmp_dir:
        staging_dir = tmp_dir
    else:
        staging_dir = os.path.join(os.path.dirname(os.path.normpath(UPLOAD_DIR)), ".tmp_uploads")
    os.makedirs(staging_dir, exist_ok=True)
    return staging_dir


def _flush_and_rewind(fh: BinaryIO) -> None:
    """Force l'écriture disque et rembobine le descripteur de fichier."""
    fh.flush()
    fh.seek(0)


class EchoStagedMultiPartParser(MultiPartParser):
    """Parseur multipart streamé directement sur disque sans bufferisation RAM."""

    def __init__(
        self,
        headers: Headers,
        stream: Any,
        *,
        staging_dir: str,
        max_bytes: int | None = None,
        write_buffer_bytes: int = 4 * 1024 * 1024,
        **kwargs: Any,
    ) -> None:
        super().__init__(headers, stream, **kwargs)
        self.staging_dir = staging_dir
        self.max_bytes = max_bytes
        self.write_buffer_bytes = max(65536, int(write_buffer_bytes))
        self._staged_paths: list[str] = []
        self._part_buffers: dict[int, bytearray] = {}

    def on_headers_finished(self) -> None:
        _, options = parse_options_header(self._current_part.content_disposition)
        try:
            self._current_part.field_name = _user_safe_decode(options[b"name"], self._charset)
        except KeyError:
            raise MultiPartException('The Content-Disposition header field "name" must be provided.')
        if b"filename" in options:
            self._current_files += 1
            if self._current_files > self.max_files:
                raise MultiPartException(f"Too many files. Maximum number of files is {self.max_files}.")
            filename = _user_safe_decode(options[b"filename"], self._charset)
            stage_path = os.path.join(self.staging_dir, f"upload_{uuid.uuid4().hex}.part")
            fh = open(stage_path, "w+b", buffering=self.write_buffer_bytes)
            self._files_to_close_on_error.append(fh)  # type: ignore[arg-type]
            self._staged_paths.append(stage_path)
            upload = UploadFile(
                file=fh,  # type: ignore[arg-type]
                size=0,
                filename=filename,
                headers=Headers(raw=self._current_part.item_headers),
            )
            setattr(upload, "_echo_staged_path", stage_path)
            self._part_buffers[id(upload)] = bytearray()
            self._current_part.file = upload
        else:
            self._current_fields += 1
            if self._current_fields > self.max_fields:
                raise MultiPartException(f"Too many fields. Maximum number of fields is {self.max_fields}.")
            self._current_part.file = None

    async def parse(self) -> FormData:
        if "content-type" not in self.headers:
            raise MultiPartException("Missing Content-Type header.")

        _, params = parse_options_header(self.headers["Content-Type"])
        charset = params.get(b"charset", "utf-8")
        if isinstance(charset, bytes):
            charset = charset.decode("latin-1")
        try:
            self._charset = codecs.lookup(charset).name
        except LookupError:
            self._charset = "latin-1"
        try:
            boundary = params[b"boundary"]
        except KeyError:
            raise MultiPartException("Missing boundary in multipart.")

        callbacks: MultipartCallbacks = {
            "on_part_begin": self.on_part_begin,
            "on_part_data": self.on_part_data,
            "on_part_end": self.on_part_end,
            "on_header_field": self.on_header_field,
            "on_header_value": self.on_header_value,
            "on_header_end": self.on_header_end,
            "on_headers_finished": self.on_headers_finished,
            "on_end": self.on_end,
        }

        async def _drain_pending() -> None:
            for part, data in self._file_parts_to_write:
                uf = part.file
                assert uf is not None
                buf = self._part_buffers[id(uf)]
                buf.extend(data)
                uf.size = (uf.size or 0) + len(data)
                if self.max_bytes is not None and uf.size > self.max_bytes:
                    raise ValueError("FILE_TOO_LARGE")
                if len(buf) >= self.write_buffer_bytes:
                    payload = bytes(buf)
                    buf.clear()
                    await asyncio.to_thread(uf.file.write, payload)
            for part in self._file_parts_to_finish:
                uf = part.file
                assert uf is not None
                buf = self._part_buffers.pop(id(uf), None)
                if buf:
                    payload = bytes(buf)
                    buf.clear()
                    await asyncio.to_thread(uf.file.write, payload)
                await asyncio.to_thread(_flush_and_rewind, uf.file)
            self._file_parts_to_write.clear()
            self._file_parts_to_finish.clear()

        try:
            parser = multipart.MultipartParser(boundary, callbacks)
            async for chunk in self.stream:
                parser.write(chunk)
                await _drain_pending()
            parser.finalize()
            await _drain_pending()
        except BaseException as exc:
            for fh in self._files_to_close_on_error:
                try:
                    fh.close()
                except Exception:
                    pass
            for path in self._staged_paths:
                _unlink_silent(path)
            if isinstance(exc, FormParserError):
                raise MultiPartException("Invalid multipart data.") from exc
            raise

        return FormData(self.items)


async def parse_staged_multipart(
    request: Any,
    max_bytes: int | None = None,
    write_buffer_bytes: int = 4 * 1024 * 1024,
) -> tuple[FormData, list[str]]:
    """Parse une requête multipart en écrivant les fichiers par blocs vers le staging disque."""
    if not str(request.headers.get("content-type", "")).lower().startswith("multipart/"):
        raise MultiPartException("Invalid Content-Type for multipart upload.")
    parser = EchoStagedMultiPartParser(
        request.headers,
        request.stream(),
        staging_dir=get_echo_staging_dir(),
        max_bytes=max_bytes,
        write_buffer_bytes=write_buffer_bytes,
    )
    return (await parser.parse(), list(parser._staged_paths))


class EchoStorageProvider:
    """
    Fournisseur de stockage souverain ECHO V6 :
    - Avec chat_id : écrit dans /app/backend/data/users/{uid}/files/{filename},
      lie dans /users/{uid}/chats/{cid}/files/{filename}, et indexe dans session.db + identity.db (echo_resources).
    - Sans chat_id : écrit dans /app/backend/data/users/{uid}/files/{filename}
      et indexe dans identity.db (echo_resources).
    """

    @staticmethod
    def upload_file_streamed(
        file: BinaryIO,
        filename: str,
        tags: Dict[str, str],
        max_bytes: int = 4096 * 1024 * 1024,
        chunk_size: int = 4 * 1024 * 1024,
        compute_hash: bool = False,
        staged_path: str | None = None,
    ) -> Tuple[int, str, str]:
        """Écrit le flux par blocs de 4 MiB (ou adopte un fichier stagé) avec SHA-256 optionnel et plafond."""
        if staged_path and os.path.isfile(staged_path):
            if file is not None and not getattr(file, "closed", True):
                file.flush()
                file.close()

            total_bytes = os.path.getsize(staged_path)
            if total_bytes == 0:
                _unlink_silent(staged_path)
                raise ValueError(ERROR_MESSAGES.EMPTY_CONTENT)
            if total_bytes > max_bytes:
                _unlink_silent(staged_path)
                raise ValueError("FILE_TOO_LARGE")

            if compute_hash:
                hasher = hashlib.sha256()
                with open(staged_path, "rb") as f_src:
                    while True:
                        chunk = f_src.read(chunk_size)
                        if not chunk:
                            break
                        hasher.update(chunk)
                digest = hasher.hexdigest()
            else:
                digest = ""

            ctx = _resolve_vault_context(filename, tags)
            primary_path = ctx["primary_path"]
            try:
                os.replace(staged_path, primary_path)
            except OSError as exc:
                if exc.errno == errno.ENAMETOOLONG:
                    raise
                if exc.errno == errno.EXDEV:
                    try:
                        with open(staged_path, "rb") as f_src, open(primary_path, "wb") as f_dst:
                            while True:
                                chunk = f_src.read(chunk_size)
                                if not chunk:
                                    break
                                f_dst.write(chunk)
                    except Exception:
                        _unlink_silent(primary_path)
                        raise
                    _unlink_silent(staged_path)
                else:
                    _unlink_silent(primary_path)
                    _unlink_silent(staged_path)
                    raise

            _finalize_vault_mirrors_and_index(ctx)
            return total_bytes, primary_path, digest

        ctx = _resolve_vault_context(filename, tags)
        primary_path = ctx["primary_path"]
        hasher = hashlib.sha256() if compute_hash else None
        total_bytes = 0

        try:
            with open(primary_path, "wb") as f_out:
                while True:
                    chunk = file.read(chunk_size)
                    if not chunk:
                        break
                    if total_bytes + len(chunk) > max_bytes:
                        raise ValueError("FILE_TOO_LARGE")
                    f_out.write(chunk)
                    if hasher is not None:
                        hasher.update(chunk)
                    total_bytes += len(chunk)
        except Exception:
            _unlink_silent(primary_path)
            raise

        if total_bytes == 0:
            _unlink_silent(primary_path)
            raise ValueError(ERROR_MESSAGES.EMPTY_CONTENT)

        _finalize_vault_mirrors_and_index(ctx)
        return total_bytes, primary_path, (hasher.hexdigest() if hasher is not None else "")

    @staticmethod
    def upload_file(
        file: BinaryIO, filename: str, tags: Dict[str, str]
    ) -> Tuple[bytes, str]:
        contents = file.read()
        if not contents:
            raise ValueError(ERROR_MESSAGES.EMPTY_CONTENT)

        ctx = _resolve_vault_context(filename, tags)
        primary_path = ctx["primary_path"]
        with open(primary_path, "wb") as f_out:
            f_out.write(contents)

        _finalize_vault_mirrors_and_index(ctx)
        return contents, primary_path

    @staticmethod
    def link_existing_file_to_chat(
        user_id: str,
        chat_id: str,
        file_id: str,
        file_path: str = "",
        orig_name: str = "",
        mime: str = "",
        message_id: str | None = None,
    ) -> str | None:
        """Lie un fichier global existant vers la session via symlink strict et l'indexe dans session.db."""
        if not user_id or not chat_id or not file_id:
            return None

        ensure_echo_sys_path()
        from echo_constants import FILE_INGESTION_STATUS
        from echo_db_schema import DB_KIND_SESSION, ensure_db
        from echo_paths import (
            get_echo_db_path,
            get_echo_session_path,
            resolve_upload_file_path,
            sanitize_echo_id,
        )
        from echo_state_manager import EchoStateManager

        safe_uid = sanitize_echo_id(user_id)
        safe_cid = sanitize_echo_id(chat_id)

        src_path: str | None = None
        if file_path and os.path.isfile(file_path):
            src_path = os.path.realpath(file_path)
        else:
            resolved = resolve_upload_file_path(safe_uid, file_id)
            if resolved and os.path.isfile(resolved):
                src_path = os.path.realpath(resolved)
        if not src_path:
            return None

        session_files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        os.makedirs(session_files_dir, exist_ok=True)
        src_basename = os.path.basename(src_path)
        chat_file_path = os.path.join(session_files_dir, src_basename)
        _create_vault_symlink(src_path, chat_file_path)

        converted_src = os.path.splitext(src_path)[0] + "_converted.md"
        if os.path.isfile(converted_src):
            converted_dst = os.path.splitext(chat_file_path)[0] + "_converted.md"
            _create_vault_symlink(os.path.realpath(converted_src), converted_dst)

        ensure_db(get_echo_db_path(safe_uid, safe_cid), DB_KIND_SESSION)
        sm_session = EchoStateManager(user_id=safe_uid, chat_id=safe_cid)
        if sm_session.get_resource(file_id) is None:
            global_res = (
                EchoStateManager(user_id=safe_uid, chat_id=None).get_resource(file_id)
                or {}
            )
            pending_status = FILE_INGESTION_STATUS.get(
                "PENDING_INGESTION", "pending_ingestion"
            )
            resolved_name = (
                orig_name
                or global_res.get("name")
                or (src_basename.split("_", 1)[1] if "_" in src_basename else src_basename)
            )
            resolved_mime = (
                mime
                or global_res.get("mime")
                or mimetypes.guess_type(resolved_name)[0]
                or "application/octet-stream"
            )
            res_type = global_res.get("resource_type") or _infer_resource_type(
                resolved_mime
            )
            sm_session.save_resource(
                id=file_id,
                name=resolved_name,
                resource_type=res_type,
                status=global_res.get("status") or pending_status,
                mime=resolved_mime,
                summary=global_res.get("summary"),
                storage_path=chat_file_path,
                message_id=message_id,
            )

        return chat_file_path

    @staticmethod
    def unlink_file_from_chat(
        user_id: str,
        chat_id: str,
        rel_path: str,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Délie un fichier (et ses compagnons) d'une session et nettoie session.db + Qdrant."""
        ensure_echo_sys_path()
        from echo_constants import CODEX_DIR_NAME
        from echo_paths import (
            get_echo_global_path,
            get_echo_session_path,
            resolve_confined_codex_path,
            sanitize_echo_id,
        )
        from echo_state_manager import EchoStateManager

        safe_uid = sanitize_echo_id(user_id)
        safe_cid = sanitize_echo_id(chat_id)
        files_dir = get_echo_session_path(safe_uid, safe_cid, "files")
        glob_files = get_echo_global_path(safe_uid, "files")

        clean_rel, target_abs = resolve_confined_codex_path(
            files_dir,
            rel_path,
            allowed_symlink_roots=(files_dir, glob_files),
        )

        if not os.path.lexists(target_abs):
            return {
                "found": False,
                "path": clean_rel,
                "deleted": [],
                "file_ids": [],
                "resource_type": "binary",
            }

        if not os.path.islink(target_abs) and os.path.isdir(target_abs):
            try:
                from echo_i18n import normalize_lang, resolve_user_locale_tz, t  # type: ignore
            except ImportError:
                import sys
                from pathlib import Path

                local_libs = Path(__file__).resolve().parents[4] / "14-owui-libs"
                if local_libs.is_dir() and str(local_libs) not in sys.path:
                    sys.path.insert(0, str(local_libs))
                from echo_i18n import normalize_lang, resolve_user_locale_tz, t  # type: ignore
            eff_lang = lang
            if not eff_lang:
                bcp47, _ = resolve_user_locale_tz(user_id, None)
                eff_lang = normalize_lang(bcp47)
            raise ValueError(t("echo.be.storage.dir_delete_unsupported", eff_lang))

        _unlink_silent(target_abs)
        deleted = [clean_rel]

        sm_session = EchoStateManager(user_id=safe_uid, chat_id=safe_cid)
        basename = os.path.basename(target_abs)
        file_id = ""
        if "_" in basename:
            file_id = basename.split("_", 1)[0]
        else:
            norm_target = os.path.normpath(target_abs)
            for item in sm_session.get_resources() or []:
                sp = item.get("storage_path") or ""
                if sp and os.path.normpath(sp) == norm_target:
                    file_id = str(item.get("id") or "")
                    break

        if not target_abs.endswith("_converted.md"):
            conv_abs = os.path.splitext(target_abs)[0] + "_converted.md"
            if os.path.lexists(conv_abs) and (
                os.path.islink(conv_abs) or os.path.isfile(conv_abs)
            ):
                _unlink_silent(conv_abs)
                conv_rel = os.path.splitext(clean_rel)[0] + "_converted.md"
                if conv_rel not in deleted:
                    deleted.append(conv_rel)

        if file_id:
            for name in _purge_file_entries_in_dir(files_dir, file_id=file_id):
                if name not in deleted:
                    deleted.append(name)

        res_type = "binary"
        should_purge_qdrant = False
        if file_id:
            res = sm_session.get_resource(file_id)
            if res is not None:
                res_type = res.get("resource_type") or res_type
                if not str(res.get("storage_path") or "").startswith(
                    f"{CODEX_DIR_NAME}/"
                ):
                    sm_session.delete_resource(file_id)
                    should_purge_qdrant = True
            else:
                should_purge_qdrant = True

        if should_purge_qdrant and file_id:
            _purge_file_rag_points(safe_uid, file_id, chat_id=safe_cid)

        return {
            "found": True,
            "path": clean_rel,
            "deleted": deleted,
            "file_ids": [file_id] if file_id else [],
            "resource_type": res_type,
        }

    @staticmethod
    def get_file(file_path: str) -> str:
        if file_path and os.path.isfile(file_path):
            return file_path
        basename = os.path.basename(file_path or "")
        candidate = os.path.join(UPLOAD_DIR, basename)
        if basename and os.path.isfile(candidate):
            return candidate
        return file_path

    @staticmethod
    def record_removal_aec(
        safe_uid: str,
        safe_cid: str,
        resource_type: str | None,
        target_name: str,
        *,
        resource_id: str | None = None,
        workspace: str | None = None,
        reverted_to_vault: bool = False,
        deleted_from_vault: bool = False,
    ) -> None:
        """Enregistre un événement AEC de retrait ou suppression de fichier de session."""
        ensure_echo_sys_path()
        from echo_aec import EchoAEC
        from echo_state_manager import EchoStateManager

        try:
            sm = EchoStateManager(user_id=safe_uid, chat_id=safe_cid)
            EchoAEC.record_resource_removal_event(
                sm,
                resource_type,
                target_name,
                resource_id=resource_id,
                workspace=workspace,
                reverted_to_vault=reverted_to_vault,
                deleted_from_vault=deleted_from_vault,
            )
        except Exception as exc:
            log.warning(
                "[ECHO-STORAGE] record_removal_aec(%s, %s) échoué: %s",
                safe_cid,
                target_name,
                exc,
            )

    @staticmethod
    def delete_file(
        file_path: str,
        *,
        user_id: str | None = None,
        file_id: str | None = None,
        filename: str | None = None,
    ) -> Dict[str, Any]:
        """Supprime un fichier mono-utilisateur (disque, compagnons, sessions et Qdrant)."""
        if not file_path and not (user_id and file_id):
            return {
                "user_id": None,
                "file_id": "",
                "filename": filename or "",
                "affected_chats": [],
            }

        ensure_echo_sys_path()
        from echo_paths import ECHO_USERS_ROOT, sanitize_echo_id
        from echo_state_manager import EchoStateManager

        basename = os.path.basename(file_path or "")
        resolved_file_id = str(file_id or "").strip() or (
            basename.split("_", 1)[0] if "_" in basename else basename
        )
        resolved_name = str(filename or "").strip() or (
            basename.split("_", 1)[1] if "_" in basename else basename
        )

        detected_uid: str | None = None
        if file_path:
            norm_path = os.path.normpath(file_path)
            norm_users_root = os.path.normpath(ECHO_USERS_ROOT)
            try:
                if os.path.commonpath([norm_users_root, norm_path]) == norm_users_root:
                    rel_parts = os.path.relpath(norm_path, norm_users_root).split(os.sep)
                    if rel_parts and rel_parts[0] not in ("", ".", ".."):
                        detected_uid = rel_parts[0]
            except ValueError:
                pass
        if detected_uid is None and user_id:
            detected_uid = sanitize_echo_id(user_id, fallback="") or None

        if file_path:
            _unlink_silent(file_path)
        _purge_file_entries_in_dir(
            UPLOAD_DIR, file_id=resolved_file_id, primary_basename=basename
        )

        affected_chats: list[Dict[str, Any]] = []
        if detected_uid:
            _purge_file_entries_in_dir(
                os.path.join(ECHO_USERS_ROOT, detected_uid, "files"),
                file_id=resolved_file_id,
                primary_basename=basename,
            )
            if resolved_file_id:
                try:
                    EchoStateManager(
                        user_id=detected_uid, chat_id=None
                    ).delete_resource(resolved_file_id)
                except Exception:
                    pass

            chats_dir = os.path.join(ECHO_USERS_ROOT, detected_uid, "chats")
            if os.path.isdir(chats_dir):
                try:
                    with os.scandir(chats_dir) as chat_entries:
                        for entry in chat_entries:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            info = _cleanup_session_file_state(
                                detected_uid,
                                entry.name,
                                resolved_file_id,
                                primary_basename=basename,
                            )
                            if info is not None:
                                affected_chats.append(info)
                except OSError:
                    pass

            if resolved_file_id:
                if any(c.get("preserved_in_codex") for c in affected_chats):
                    for c in affected_chats:
                        if c.get("should_purge_qdrant"):
                            _purge_file_rag_points(
                                detected_uid,
                                resolved_file_id,
                                chat_id=c["chat_id"],
                            )
                else:
                    _purge_file_rag_points(detected_uid, resolved_file_id)

        return {
            "user_id": detected_uid,
            "file_id": resolved_file_id,
            "filename": resolved_name,
            "affected_chats": affected_chats,
        }

    @staticmethod
    async def finalize_file_deletion(
        file_id: str,
        file_path: str | None,
        *,
        user_id: str | None = None,
        filename: str | None = None,
        linked_chat_ids: list[str] | None = None,
        storage: Any = None,
    ) -> Dict[str, Any]:
        """Orchestre la suppression physique, le détachement chat et l'AEC associé."""
        target_storage = storage
        if target_storage is None:
            from open_webui.storage.provider import Storage

            target_storage = Storage

        if target_storage is EchoStorageProvider or isinstance(
            target_storage, EchoStorageProvider
        ):
            res = await asyncio.to_thread(
                target_storage.delete_file,
                file_path or "",
                user_id=user_id,
                file_id=file_id,
                filename=filename,
            )
        else:
            if file_path:
                await asyncio.to_thread(target_storage.delete_file, file_path)
            res = {
                "user_id": user_id,
                "file_id": file_id,
                "filename": filename or "",
                "affected_chats": [],
            }

        from open_webui.models.chats import Chats

        ensure_echo_sys_path()
        from echo_constants import CODEX_FILES_DOMAIN_NAME
        from echo_paths import get_codex_lock, sanitize_echo_id

        safe_uid = res.get("user_id") or (
            sanitize_echo_id(user_id, fallback="") if user_id else ""
        )
        affected_by_cid = {
            c["chat_id"]: c
            for c in (res.get("affected_chats") or [])
            if c.get("chat_id")
        }
        all_cids = list(
            dict.fromkeys([*(linked_chat_ids or []), *affected_by_cid.keys()])
        )

        for cid in all_cids:
            async def _process_chat(chat_id: str = cid) -> None:
                if file_id:
                    try:
                        await Chats.detach_files_from_chat(chat_id, [file_id])
                    except Exception as exc:
                        log.warning(
                            "[ECHO-STORAGE] detach_files_from_chat(%s, %s) échoué: %s",
                            chat_id,
                            file_id,
                            exc,
                        )
                if chat_id in affected_by_cid and safe_uid:
                    info = affected_by_cid[chat_id]
                    target_name = (
                        info.get("name")
                        or res.get("filename")
                        or ", ".join(info.get("deleted") or [])
                        or file_id
                    )
                    await asyncio.to_thread(
                        EchoStorageProvider.record_removal_aec,
                        safe_uid,
                        chat_id,
                        info.get("resource_type"),
                        target_name,
                        resource_id=file_id,
                        workspace=CODEX_FILES_DOMAIN_NAME,
                        deleted_from_vault=True,
                    )

            if safe_uid:
                async with get_codex_lock(safe_uid, cid):
                    await _process_chat()
            else:
                await _process_chat()

        return res

    @staticmethod
    def delete_all_files() -> None:
        """Supprime tous les fichiers de transit du stockage local (UPLOAD_DIR)."""
        if os.path.exists(UPLOAD_DIR):
            for filename in os.listdir(UPLOAD_DIR):
                file_path = os.path.join(UPLOAD_DIR, filename)
                try:
                    if os.path.islink(file_path) or os.path.isfile(file_path):
                        os.unlink(file_path)
                    elif os.path.isdir(file_path):
                        shutil.rmtree(file_path)
                except Exception as e:
                    log.error("[ECHO-STORAGE] Erreur suppression transit %s: %s", file_path, e)
