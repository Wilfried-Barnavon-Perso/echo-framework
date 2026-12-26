import asyncio
import csv
import errno
import hashlib
import logging
import os
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, StreamingResponse
from open_webui.config import BYPASS_ADMIN_ACCESS_CONTROL, STORAGE_LOCAL_CACHE, STORAGE_PROVIDER, UPLOAD_DIR
from open_webui.constants import ERROR_MESSAGES
from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.echo.storage import EchoStorageProvider
from open_webui.events import EVENTS, publish_event
from open_webui.internal.db import get_async_db_context, get_async_session
from open_webui.models.access_grants import AccessGrants
from open_webui.models.channels import Channels
from open_webui.models.chats import Chats
from open_webui.models.config import Config
from open_webui.models.files import (
    FileForm,
    FileListResponse,
    FileModel,
    FileModelResponse,
    Files,
)
from open_webui.models.groups import Groups
from open_webui.models.knowledge import Knowledges
from open_webui.models.users import Users
from open_webui.routers.audio import transcribe
from open_webui.storage.provider import Storage
from open_webui.utils.auth import get_admin_user, get_verified_user
from open_webui.utils.misc import calculate_sha256_string, strict_match_mime_type
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

router = APIRouter()


from open_webui.utils.access_control.files import has_access_to_file
from open_webui.utils.json_codec import JSONCodec

try:
    ensure_echo_sys_path()
    from echo_constants import ECHO_MAX_FILE_UPLOAD_SIZE_MB
except Exception:
    ECHO_MAX_FILE_UPLOAD_SIZE_MB = 4096

# Upload File
# What was entrusted here was given in good faith. Let it
# be returned the same way, whole and undiminished.


def _is_text_file(file_path: str, chunk_size: int = 8192) -> bool:
    """Check if a file is likely a text file by reading a chunk and decoding it.

    Tries UTF-8 first, then falls back to Latin-1 (which accepts every byte
    in 0x00–0xFF) so that legacy-encoded files from Windows environments are
    not misclassified as binary.

    This catches files whose extensions are mis-mapped by mimetypes/browsers
    (e.g. TypeScript .ts → video/mp2t) without maintaining an extension whitelist.
    """
    try:
        resolved = Storage.get_file(file_path)
        with open(resolved, 'rb') as f:
            chunk = f.read(chunk_size)
        if not chunk:
            return False
        # Null bytes are a strong indicator of binary content
        if b'\x00' in chunk:
            return False
        try:
            chunk.decode('utf-8')
        except UnicodeDecodeError:
            # Latin-1 always succeeds (every byte is valid), so this
            # effectively just means "the file has no null bytes and is
            # therefore likely text, even if not valid UTF-8".
            chunk.decode('latin-1')
        return True
    except Exception:
        return False


def _cleanup_local_cache(file_path: str) -> None:
    """Remove the local cached copy of a cloud-stored file after processing."""
    if STORAGE_LOCAL_CACHE or STORAGE_PROVIDER == 'local':
        return
    try:
        local_filename = os.path.basename(file_path)
        local_path = os.path.join(UPLOAD_DIR, local_filename)
        if os.path.isfile(local_path):
            os.remove(local_path)
            log.debug('Cleaned up local cache: %s', local_path)
    except OSError as e:
        log.warning(f'Failed to clean up local cache for {file_path}: {e}')


def _matches_configured_mime_type(supported: list[str] | str, content_type: str) -> bool:
    if isinstance(supported, str):
        supported = supported.split(',')
    supported = [item.strip() for item in (supported or []) if item.strip()]
    if not supported:
        return False
    return bool(strict_match_mime_type(supported, content_type))


def _media_supported_for_extraction(
    content_extraction_engine: str | None, supported: list[str] | str | None, content_type: str
) -> bool:
    if supported is None:
        return content_extraction_engine == 'external'
    return bool(content_extraction_engine and _matches_configured_mime_type(supported, content_type))


async def _store_bypass_file_content(request, file_id: str, content: Optional[str], user, db):
    text = content or ''
    await Files.update_file_data_by_id(file_id, {'content': text, 'status': 'completed'}, db=db)
    await Files.update_file_hash_by_id(file_id, calculate_sha256_string(text), db=db)
    file_obj = await Files.get_file_by_id(id=file_id, db=db)
    await publish_event(
        request,
        EVENTS.RETRIEVAL_CONTENT_PROCESSED,
        actor=user,
        subject_id=file_id,
        subject_type='file',
        data={'collection_name': None, 'filename': file_obj.filename if file_obj else ''},
    )


async def process_uploaded_file(
    request,
    file,
    file_path,
    file_item,
    file_metadata,
    user,
    db: Optional[AsyncSession] = None,
):
    async def _process_handler(db_session):
        try:
            if file_metadata.get('knowledge_id'):
                raise HTTPException(status_code=403, detail='Knowledge collections are disabled in ECHO')
            await Files.update_file_data_by_id(file_item.id, {'status': 'processing'}, db=db_session)
            content_type = file.content_type

            # Detect mis-labeled text files (e.g. .ts → video/mp2t)
            if content_type and content_type.startswith(('image/', 'video/')):
                if _is_text_file(file_path):
                    content_type = 'text/plain'

            stt_supported = await Config.get('audio.stt.supported_content_types', [])
            content_extraction_engine = await Config.get('rag.content_extraction_engine')
            content_extraction_supported_media_mime_types = await Config.get(
                'rag.content_extraction.supported_media_mime_types'
            )

            if content_type and strict_match_mime_type(stt_supported, content_type):
                # Audio / STT-supported files → transcribe then index
                file_path_processed = await asyncio.to_thread(Storage.get_file, file_path)
                result = await transcribe(
                    request,
                    file_path_processed,
                    file_metadata,
                    user,
                )
                await _store_bypass_file_content(
                    request,
                    file_item.id,
                    result.get('text', ''),
                    user=user,
                    db=db_session,
                )

            elif (
                content_type
                and content_type.startswith(('image/', 'video/'))
                and not _media_supported_for_extraction(
                    content_extraction_engine, content_extraction_supported_media_mime_types, content_type
                )
            ):
                if content_type.startswith('video/'):
                    # Keep videos for multimodal processing; text extraction can time out detecting their encoding.
                    log.info('Video file detected (%s), skipping text extraction', content_type)
                else:
                    raise Exception(f'File type {content_type} is not supported for processing')

            else:
                # Documents, or media files explicitly enabled for the
                # configured content extraction engine.
                if not content_type:
                    log.info('File type %s is not provided, but trying to process anyway', file.content_type)
                await _store_bypass_file_content(
                    request,
                    file_item.id,
                    '',
                    user=user,
                    db=db_session,
                )

            # Auto-link to Knowledge Collection when uploaded from one (#24807).
            # Mirrors POST /knowledge/{id}/file/add so linking doesn't depend
            # on the frontend staying connected after upload.
            knowledge_id = file_metadata.get('knowledge_id')
            if knowledge_id:
                try:
                    # Gate like POST /knowledge/{id}/file/add: a client-supplied
                    # metadata.knowledge_id must not let a non-writer attach files (CWE-862/863).
                    knowledge = await Knowledges.get_knowledge_by_id(id=knowledge_id, db=db_session)
                    can_write = bool(knowledge) and (
                        knowledge.user_id == user.id
                        or user.role == 'admin'
                        or await AccessGrants.has_access(
                            user_id=user.id,
                            resource_type='knowledge',
                            resource_id=knowledge.id,
                            permission='write',
                            db=db_session,
                        )
                    )
                    if not can_write:
                        log.warning(
                            f'Refusing to auto-link file {file_item.id} to knowledge '
                            f'{knowledge_id}: user {user.id} lacks write access'
                        )
                    else:
                        directory_id = file_metadata.get('directory_id') or None
                        if directory_id:
                            directory = await Knowledges.get_directory_by_id(directory_id, db=db_session)
                            if not directory or directory.knowledge_id != knowledge_id:
                                log.warning(
                                    'Ignoring directory %s: not a directory of knowledge %s', directory_id, knowledge_id
                                )
                                directory_id = None

                        knowledge_file = await Knowledges.add_file_to_knowledge_by_id(
                            knowledge_id=knowledge_id,
                            file_id=file_item.id,
                            user_id=user.id,
                            directory_id=directory_id,
                            db=db_session,
                        )
                        if not knowledge_file:
                            raise Exception(f'Failed to link file {file_item.id} to knowledge {knowledge_id}')
                        try:
                            await _store_bypass_file_content(
                                request,
                                file_item.id,
                                '',
                                user=user,
                                db=db_session,
                            )
                        except Exception:
                            await Knowledges.remove_file_from_knowledge_by_id(knowledge_id, file_item.id, db=db_session)
                            raise
                        log.info('Linked file %s to knowledge %s', file_item.id, knowledge_id)
                except Exception as e:
                    log.warning(f'Failed to link file {file_item.id} to knowledge {knowledge_id}: {e}')
                    raise

            # Completion includes the durable knowledge link, when requested.
            await Files.update_file_data_by_id(file_item.id, {'status': 'completed', 'error': None}, db=db_session)

        except Exception as e:
            log.error(f'Error processing file: {file_item.id}')
            await Files.update_file_data_by_id(
                file_item.id,
                {
                    'status': 'failed',
                    'error': str(e.detail) if hasattr(e, 'detail') else str(e),
                },
                db=db_session,
            )

    try:
        if db:
            await _process_handler(db)
        else:
            async with get_async_db_context() as db_session:
                await _process_handler(db_session)
    finally:
        _cleanup_local_cache(file_path)


async def _resolve_upload_max_bytes() -> tuple[int, int]:
    config_max_mb = await Config.get('rag.file.max_size')
    effective_max_mb = (
        min(int(config_max_mb), ECHO_MAX_FILE_UPLOAD_SIZE_MB)
        if config_max_mb
        else ECHO_MAX_FILE_UPLOAD_SIZE_MB
    )
    return effective_max_mb, effective_max_mb * 1024 * 1024


async def get_max_file_size_bytes() -> int | None:
    max_size = await Config.get('rag.file.max_size')
    if max_size and int(max_size) > 0:
        return int(max_size) * 1024 * 1024
    return None


@router.post('/', response_model=FileModelResponse)
async def upload_file(
    request: Request,
    background_tasks: BackgroundTasks,
    process: bool = Query(True),
    process_in_background: bool = Query(True),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    # [ECHO-V6-HOOK] Streaming multipart direct vers .tmp_uploads/<uuid>.part + adoption os.replace() O(1)
    from starlette.datastructures import UploadFile as StarletteUploadFile
    from starlette.formparsers import MultiPartException
    from open_webui.echo.storage import _unlink_silent, parse_staged_multipart

    effective_max_mb, max_bytes = await _resolve_upload_max_bytes()
    staged_paths: list[str] = []
    form = None
    try:
        try:
            form, staged_paths = await parse_staged_multipart(request, max_bytes=max_bytes)
        except ValueError as ve:
            if str(ve) == 'FILE_TOO_LARGE':
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{effective_max_mb} MB'),
                )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
        except MultiPartException as me:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(me))

        raw_file = form.get('file')
        if not isinstance(raw_file, StarletteUploadFile):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=ERROR_MESSAGES.DEFAULT('Missing file field'),
            )
        raw_metadata = form.get('metadata')
        metadata = raw_metadata if isinstance(raw_metadata, (dict, str)) else None

        result = await upload_file_handler(
            request,
            file=raw_file,
            metadata=metadata,
            process=process,
            process_in_background=process_in_background,
            user=user,
            background_tasks=background_tasks,
            db=db,
        )
    finally:
        if form is not None:
            for _, val in form.multi_items():
                if isinstance(val, StarletteUploadFile) and not getattr(val.file, 'closed', True):
                    try:
                        await val.close()
                    except Exception:
                        pass
        for sp in staged_paths:
            _unlink_silent(sp)

    if isinstance(result, dict):
        result_id = result.get('id')
        result_filename = result.get('filename')
        result_meta = result.get('meta') or {}
    else:
        result_id = result.id
        result_filename = result.filename
        result_meta = result.meta or {}

    result_content_type = (
        result_meta.get('content_type') if isinstance(result_meta, dict) else getattr(result_meta, 'content_type', None)
    )
    await publish_event(
        request,
        EVENTS.FILE_UPLOADED,
        actor=user,
        subject_id=result_id,
        data={'filename': result_filename, 'content_type': result_content_type},
    )
    return result


async def upload_file_handler(
    request: Request,
    file: UploadFile = File(...),
    metadata: Optional[dict | str] = Form(None),
    process: bool = Query(True),
    process_in_background: bool = Query(True),
    user=Depends(get_verified_user),
    background_tasks: Optional[BackgroundTasks] = None,
    db: Optional[AsyncSession] = None,
):
    log.info('file.content_type: %s %s', file.content_type, process)

    if isinstance(metadata, str):
        try:
            metadata = JSONCodec.loads(metadata)
        except JSONCodec.JSONDecodeError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Invalid metadata format'),
            )
    file_metadata = metadata if metadata else {}

    try:
        unsanitized_filename = file.filename
        filename = os.path.basename(unsanitized_filename)

        file_extension = os.path.splitext(filename)[1]
        # Remove the leading dot from the file extension and lowercase it
        file_extension = file_extension[1:].lower() if file_extension else ''

        allowed_file_extensions = await Config.get('rag.file.allowed_extensions')
        if process and allowed_file_extensions:
            allowed_file_extensions = [ext for ext in allowed_file_extensions if ext]

            if file_extension not in allowed_file_extensions:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT(f'File type {file_extension} is not allowed'),
                )

        knowledge_id = file_metadata.get('knowledge_id')
        if knowledge_id:
            raise HTTPException(status_code=403, detail='Knowledge collections are disabled in ECHO')

        # Prefer readable storage names for admins, but fall back if the filesystem rejects it.
        id = str(uuid.uuid4())
        name = filename
        filename = f'{id}_{filename}'
        tags = {
            'OpenWebUI-User-Email': user.email,
            'OpenWebUI-User-Id': user.id,
            'OpenWebUI-User-Name': user.name,
            'OpenWebUI-File-Id': id,
            # [ECHO-V6-HOOK] Contextual tags for EchoStorageProvider direct session/global vault routing
            'Echo-Chat-Id': str(
                file_metadata.get('chat_id')
                or request.query_params.get('chat_id')
                or request.headers.get('X-Chat-Id')
                or ''
            ).strip(),
            'Echo-Message-Id': str(file_metadata.get('message_id') or '').strip(),
            'Echo-Original-Name': name,
            'Echo-Mime-Type': str(file.content_type or 'application/octet-stream'),
        }
        effective_max_mb, max_bytes = await _resolve_upload_max_bytes()
        staged_path = getattr(file, '_echo_staged_path', None)

        try:
            if hasattr(Storage, 'upload_file_streamed'):
                try:
                    file_size, file_path, streamed_hash = await asyncio.to_thread(
                        Storage.upload_file_streamed,
                        file.file,
                        filename,
                        tags,
                        max_bytes,
                        compute_hash=bool(knowledge_id),
                        staged_path=staged_path,
                    )
                except OSError as e:
                    if e.errno != errno.ENAMETOOLONG:
                        raise
                    if not getattr(file.file, 'closed', False):
                        file.file.seek(0)
                    filename = f'{id}.{file_extension}' if file_extension else id
                    file_size, file_path, streamed_hash = await asyncio.to_thread(
                        Storage.upload_file_streamed,
                        file.file,
                        filename,
                        tags,
                        max_bytes,
                        compute_hash=bool(knowledge_id),
                        staged_path=staged_path,
                    )
            else:
                try:
                    contents, file_path = await asyncio.to_thread(Storage.upload_file, file.file, filename, tags)
                except OSError as e:
                    if e.errno != errno.ENAMETOOLONG:
                        raise
                    file.file.seek(0)
                    filename = f'{id}.{file_extension}' if file_extension else id
                    contents, file_path = await asyncio.to_thread(Storage.upload_file, file.file, filename, tags)
                file_size = len(contents)
                if file_size > max_bytes:
                    await asyncio.to_thread(Storage.delete_file, file_path)
                    raise ValueError('FILE_TOO_LARGE')
                streamed_hash = file_metadata.get('file_hash') or await asyncio.to_thread(
                    lambda: hashlib.sha256(contents).hexdigest()
                )
        except ValueError as ve:
            if str(ve) == 'FILE_TOO_LARGE':
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{effective_max_mb} MB'),
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(ve),
            )
        except OSError as e:
            log.exception(e)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT(e.strerror or 'Error uploading file'),
            )

        if knowledge_id:
            await asyncio.to_thread(Storage.delete_file, file_path)
            raise HTTPException(status_code=403, detail='Knowledge collections are disabled in ECHO')

        # SHA-256 of raw uploaded bytes for incremental sync diffing.
        # If the client pre-computed and sent file_hash, use that.
        file_hash = file_metadata.get('file_hash') or streamed_hash or None

        # [ECHO-V6-HOOK] Court-circuit de l'extraction Open WebUI (loader.aload + webui.db)
        # quand ECHO gère souverainement l'ingestion (rag.bypass_embedding_and_retrieval=True).
        bypass_embedding = bool(await Config.get('rag.bypass_embedding_and_retrieval'))
        stt_supported = [
            s for s in (await Config.get('audio.stt.supported_content_types', []) or [])
            if isinstance(s, str) and s.strip()
        ]
        is_stt_audio = bool(
            stt_supported and file.content_type and strict_match_mime_type(stt_supported, file.content_type)
        )
        skip_owui_processing = bool(
            process and bypass_embedding and not knowledge_id and not is_stt_audio
        )

        file_item = await Files.insert_new_file(
            user.id,
            FileForm(
                **{
                    'id': id,
                    'filename': name,
                    'path': file_path,
                    'data': (
                        {'status': 'completed'}
                        if skip_owui_processing
                        else ({'status': 'pending'} if process else {})
                    ),
                    'meta': {
                        'name': name,
                        'content_type': (file.content_type if isinstance(file.content_type, str) else None),
                        'size': file_size,
                        'file_hash': file_hash,
                        'data': file_metadata,
                    },
                }
            ),
            db=db,
        )

        if 'channel_id' in file_metadata:
            channel = await Channels.get_channel_by_id_and_user_id(file_metadata['channel_id'], user.id, db=db)
            if channel:
                await Channels.add_file_to_channel_by_id(channel.id, file_item.id, user.id, db=db)

        if process:
            if skip_owui_processing:
                return {'status': True, **file_item.model_dump()}
            if background_tasks and process_in_background:
                background_tasks.add_task(
                    process_uploaded_file,
                    request,
                    file,
                    file_path,
                    file_item,
                    file_metadata,
                    user,
                )
                return {'status': True, **file_item.model_dump()}
            else:
                await process_uploaded_file(
                    request,
                    file,
                    file_path,
                    file_item,
                    file_metadata,
                    user,
                    db=db,
                )
                return {'status': True, **file_item.model_dump()}
        else:
            if file_item:
                return file_item
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Error uploading file'),
                )

    except HTTPException as e:
        raise e
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                ERROR_MESSAGES.EMPTY_CONTENT
                if isinstance(e, ValueError) and e.args == (ERROR_MESSAGES.EMPTY_CONTENT,)
                else ERROR_MESSAGES.DEFAULT('Error uploading file')
            ),
        )


# List Files


PAGE_SIZE = 50


@router.get('/', response_model=FileListResponse)
async def list_files(
    user=Depends(get_verified_user),
    page: int = Query(1, ge=1, description='Page number (1-indexed)'),
    content: bool = Query(True),
    db: AsyncSession = Depends(get_async_session),
):
    skip = (page - 1) * PAGE_SIZE
    user_id = None if (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL) else user.id

    return await Files.get_file_list(user_id=user_id, skip=skip, limit=PAGE_SIZE, db=db, content=content)  # [ECHO-V6-HOOK]


# Search Files


async def _search_files(filename: str, content: bool, skip: int, limit: int, user_id: str | None, db: AsyncSession):
    return await Files.search_files(user_id=user_id, filename=filename, skip=skip, limit=limit, db=db, content=content)  # [ECHO-V6-HOOK]


@router.get('/search', response_model=list[FileModelResponse])
async def search_files(
    filename: str = Query(
        ...,
        description="Filename pattern to search for. Supports wildcards such as '*.txt'",
    ),
    content: bool = Query(True),
    skip: int = Query(0, ge=0, description='Number of files to skip'),
    limit: int = Query(100, ge=1, le=1000, description='Maximum number of files to return'),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    user_id = None if (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL) else user.id
    files = await _search_files(filename, content, skip, limit, user_id, db)
    if not files:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail='No files found matching the pattern.',
        )
    return files


@router.get('/user/search', response_model=list[FileModelResponse])
async def search_user_files(
    filename: str = Query('*'),
    content: bool = Query(False),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=1000),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await _search_files(filename, content, skip, limit, user.id, db)


# Count Files


@router.get('/count', response_model=int)
async def count_files(
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    user_id = None if (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL) else user.id
    return await Files.count_files_by_user_id(user_id=user_id, db=db)


@router.get('/user/count', response_model=int)
async def count_user_files(
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await Files.count_files_by_user_id(user_id=user.id, db=db)


# Delete All Files


@router.delete('/all')
async def delete_all_files(
    request: Request, user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)
):
    result = await Files.delete_all_files(db=db)
    if result:
        try:
            await asyncio.to_thread(Storage.delete_all_files)
        except Exception as e:
            log.exception(e)
            log.error('Error deleting files')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error deleting files'),
            )
        await publish_event(request, EVENTS.FILE_DELETED_ALL, actor=user, subject_type='file')
        return {'message': 'All files deleted successfully'}
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT('Error deleting files'),
        )


# Get File By Id


@router.get('/{id}', response_model=Optional[FileModel])
async def get_file_by_id(id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user, db=db):
        return file
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


@router.get('/{id}/process/status')
async def get_file_process_status(
    id: str,
    stream: bool = Query(False),
    user=Depends(get_verified_user),
):
    # Let DB helpers own short-lived sessions so remote calls and streams do not hold pool connections.
    file = await Files.get_file_by_id(id)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user):
        if stream:
            MAX_FILE_PROCESSING_DURATION = 3600 * 2

            async def event_stream(file_id):
                for _ in range(MAX_FILE_PROCESSING_DURATION):
                    file_item = await Files.get_file_by_id(file_id)
                    if file_item:
                        data = file_item.model_dump().get('data', {})
                        status = data.get('status')

                        if status:
                            event = {'status': status}
                            if status == 'failed':
                                event['error'] = data.get('error')

                            yield f'data: {JSONCodec.dumps(event)}\n\n'
                            if status in ('completed', 'failed'):
                                break
                        else:
                            # Legacy
                            break
                    else:
                        yield f'data: {JSONCodec.dumps({"status": "not_found"})}\n\n'
                        break

                    await asyncio.sleep(1)

            return StreamingResponse(
                event_stream(file.id),
                media_type='text/event-stream',
            )
        else:
            return {'status': file.data.get('status', 'pending')}
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Get File Data Content By Id


@router.get('/{id}/data/content')
async def get_file_data_content_by_id(
    id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user, db=db):
        return {'content': file.data.get('content', '')}
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Update File Data Content By Id


class ContentForm(BaseModel):
    content: str


@router.post('/{id}/data/content/update')
async def update_file_data_content_by_id(
    request: Request,
    id: str,
    form_data: ContentForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'write', user, db=db):
        if not form_data.content.strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.EMPTY_CONTENT)

        max_size = await Config.get('rag.file.max_size')
        if max_size and len(form_data.content.encode('utf-8')) > int(max_size) * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{max_size} MB'),
            )
        try:
            await _store_bypass_file_content(
                request,
                id,
                form_data.content,
                user=user,
                db=db,
            )
            file = await Files.get_file_by_id(id=id, db=db)
        except Exception as e:
            log.exception(e)
            log.error(f'Error processing file: {id}')
            raise HTTPException(
                status_code=500, detail='Failed to process indexed text. Your changes were not fully indexed.'
            ) from e

        # [ECHO-V6-HOOK] Native OWUI knowledge vector reindexing removed in Hard-Fork Lot 1
        failed_collections = []

        await publish_event(
            request,
            EVENTS.FILE_CONTENT_UPDATED,
            actor=user,
            subject_id=id,
            data={'content_preview': form_data.content[:300]},
        )
        if failed_collections:
            raise HTTPException(
                status_code=500,
                detail='Indexed text was saved, but some knowledge collections could not be reindexed. Retry saving to complete indexing.',
            )
        return {'content': file.data.get('content', '')}
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Get File Content By Id


@router.get('/{id}/content')
async def get_file_content_by_id(
    id: str,
    user=Depends(get_verified_user),
    attachment: bool = Query(False),
    db: AsyncSession = Depends(get_async_session),
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user, db=db):
        try:
            if not file.path:
                raise HTTPException(status_code=404, detail='Original file is unavailable.')
            file_path = await asyncio.to_thread(Storage.get_file, file.path)
            file_path = Path(file_path)

            # Check if the file already exists in the cache
            if file_path.is_file():
                # Handle Unicode filenames
                filename = file.meta.get('name', file.filename)
                encoded_filename = quote(filename)  # RFC5987 encoding

                content_type = file.meta.get('content_type')
                filename = file.meta.get('name', file.filename)
                encoded_filename = quote(filename)
                headers = {}

                if attachment:
                    headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{encoded_filename}"
                else:
                    if content_type == 'application/pdf' or filename.lower().endswith('.pdf'):
                        headers['Content-Disposition'] = f"inline; filename*=UTF-8''{encoded_filename}"
                        content_type = 'application/pdf'
                    elif content_type != 'text/plain':
                        headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{encoded_filename}"

                return FileResponse(file_path, headers=headers, media_type=content_type)

            else:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=ERROR_MESSAGES.NOT_FOUND,
                )
        except HTTPException as e:
            raise e
        except Exception as e:
            log.exception(e)
            log.error('Error getting file content')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error getting file content'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


@router.get('/{id}/content/html')
async def get_html_file_content_by_id(
    id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    file_user = await Users.get_user_by_id(file.user_id, db=db)
    if not file_user or file_user.role != 'admin':
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user, db=db):
        try:
            file_path = await asyncio.to_thread(Storage.get_file, file.path)
            file_path = Path(file_path)

            # Check if the file already exists in the cache
            if file_path.is_file():
                log.info('file_path: %s', file_path)
                return FileResponse(file_path)
            else:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=ERROR_MESSAGES.NOT_FOUND,
                )
        except HTTPException as e:
            raise e
        except Exception as e:
            log.exception(e)
            log.error('Error getting file content')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error getting file content'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# [ECHO-V6-HOOK]
_OFFICE_PREVIEW_EXTENSIONS = {'.xlsx', '.xlsm', '.xls', '.csv', '.ods'}
_OFFICE_PREVIEW_MAX_BYTES = 25 * 1024 * 1024
_OFFICE_PREVIEW_MAX_CHARS = 250_000
_OFFICE_PREVIEW_MAX_REPEATED_COLS = 64


def _escape_md_cell(value: str) -> str:
    return value.replace('\r\n', ' ').replace('\n', ' ').replace('\r', ' ').replace('|', '\\|').strip()


def _rows_to_gfm_table(rows: list[list[str]]) -> str:
    if not rows:
        return ''
    max_cols = max((len(r) for r in rows), default=0)
    if max_cols == 0:
        return ''
    normalized = [r + [''] * (max_cols - len(r)) for r in rows]
    header = '| ' + ' | '.join(_escape_md_cell(c) for c in normalized[0]) + ' |'
    sep = '| ' + ' | '.join('---' for _ in range(max_cols)) + ' |'
    body = ['| ' + ' | '.join(_escape_md_cell(c) for c in r) + ' |' for r in normalized[1:]]
    return '\n'.join([header, sep, *body])


def _ods_to_markdown(file_path: Path) -> str:
    table_ns = 'urn:oasis:names:tc:opendocument:xmlns:table:1.0'
    text_ns = 'urn:oasis:names:tc:opendocument:xmlns:text:1.0'
    table_tag = f'{{{table_ns}}}table'
    table_name_attr = f'{{{table_ns}}}name'
    row_tag = f'{{{table_ns}}}table-row'
    cell_tag = f'{{{table_ns}}}table-cell'
    covered_tag = f'{{{table_ns}}}covered-table-cell'
    repeat_attr = f'{{{table_ns}}}number-columns-repeated'
    p_tag = f'{{{text_ns}}}p'

    with zipfile.ZipFile(file_path, 'r') as zf:
        content_xml = zf.read('content.xml')

    root = ET.fromstring(content_xml)
    sections: list[str] = []
    for table in root.iter(table_tag):
        rows: list[list[str]] = []
        for row in table.findall(row_tag):
            cells: list[str] = []
            for child in row:
                if child.tag not in (cell_tag, covered_tag):
                    continue
                if child.tag == cell_tag:
                    paragraphs = [''.join(p.itertext()) for p in child.findall(p_tag)]
                    cell_text = ' '.join(p for p in paragraphs if p)
                else:
                    cell_text = ''
                raw_repeat = child.attrib.get(repeat_attr, '1')
                try:
                    repeat = max(1, min(int(raw_repeat), _OFFICE_PREVIEW_MAX_REPEATED_COLS))
                except ValueError:
                    repeat = 1
                cells.extend([cell_text] * repeat)
            while cells and cells[-1] == '':
                cells.pop()
            if cells:
                rows.append(cells)
        md_table = _rows_to_gfm_table(rows)
        if md_table:
            sheet_name = table.attrib.get(table_name_attr, '').strip()
            sections.append(f'## {sheet_name}\n\n{md_table}' if sheet_name else md_table)
    return '\n\n'.join(sections)


def _csv_to_markdown(file_path: Path) -> str:
    with open(file_path, 'r', encoding='utf-8-sig', errors='replace', newline='') as f:
        rows = [row for row in csv.reader(f) if any(cell.strip() for cell in row)]
    return _rows_to_gfm_table(rows)


def _convert_spreadsheet_to_markdown_sync(file_path: Path, ext: str) -> tuple[str, bool]:
    text = ''
    if ext == '.ods':
        try:
            from markitdown import MarkItDown

            result = MarkItDown().convert(str(file_path))
            text = (getattr(result, 'text_content', None) or '').strip()
        except Exception as exc:
            log.debug('MarkItDown ODS conversion fallback for %s: %s', file_path.name, exc)
        if not text:
            text = _ods_to_markdown(file_path)
    else:
        try:
            from markitdown import MarkItDown

            result = MarkItDown().convert(str(file_path))
            text = (getattr(result, 'text_content', None) or '').strip()
        except Exception as exc:
            if ext != '.csv':
                raise
            log.debug('MarkItDown CSV conversion fallback for %s: %s', file_path.name, exc)
        if ext == '.csv' and not text:
            text = _csv_to_markdown(file_path)

    if len(text) > _OFFICE_PREVIEW_MAX_CHARS:
        return text[:_OFFICE_PREVIEW_MAX_CHARS], True
    return text, False


@router.get('/{id}/office-preview')
async def get_file_office_preview_by_id(
    id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if not (file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user, db=db)):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if not file.path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    file_path = Path(await asyncio.to_thread(Storage.get_file, file.path))
    if not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    ext = Path((file.meta.get('name', file.filename) if isinstance(file.meta, dict) else file.filename) or '').suffix.lower()
    if ext not in _OFFICE_PREVIEW_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Unsupported spreadsheet format for preview.',
        )

    if file_path.stat().st_size > _OFFICE_PREVIEW_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail='File exceeds maximum preview size.',
        )

    try:
        markdown_text, truncated = await asyncio.to_thread(_convert_spreadsheet_to_markdown_sync, file_path, ext)
    except HTTPException:
        raise
    except Exception as exc:
        log.exception('Error converting spreadsheet %s for preview: %s', file.id, exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT('Error previewing spreadsheet file'),
        )

    return {'markdown': markdown_text, 'truncated': truncated}


@router.get('/{id}/content/{file_name}')
async def get_file_content_by_id(
    id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'read', user, db=db):
        file_path = file.path

        # Handle Unicode filenames
        filename = file.meta.get('name', file.filename)
        encoded_filename = quote(filename)  # RFC5987 encoding
        headers = {'Content-Disposition': f"attachment; filename*=UTF-8''{encoded_filename}"}

        if file_path:
            file_path = await asyncio.to_thread(Storage.get_file, file_path)
            file_path = Path(file_path)

            # Check if the file already exists in the cache
            if file_path.is_file():
                return FileResponse(file_path, headers=headers)

        # Legacy records can retain a path after their original upload has disappeared.
        # Preserve their indexed text as the download fallback.
        if not file_path or not file_path.is_file():
            # File path doesn’t exist, return the content as .txt if possible
            file_content = file.data.get('content', '')
            file_name = file.filename

            # Create a generator that encodes the file content
            def generator():
                yield file_content.encode('utf-8')

            return StreamingResponse(
                generator(),
                media_type='text/plain',
                headers=headers,
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Rename File By Id


class FileRenameForm(BaseModel):
    filename: str


@router.post('/{id}/rename')
async def rename_file_by_id(
    request: Request,
    id: str,
    form_data: FileRenameForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'write', user, db=db):
        result = await Files.update_file_name_by_id(id, form_data.filename, db=db)
        if result:
            await publish_event(
                request,
                EVENTS.FILE_RENAMED,
                actor=user,
                subject_id=id,
                data={'filename': form_data.filename},
            )
            return result
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error renaming file'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Delete File By Id


@router.delete('/{id}')
async def delete_file_by_id(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    file = await Files.get_file_by_id(id, db=db)

    if not file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if file.user_id == user.id or user.role == 'admin' or await has_access_to_file(id, 'write', user, db=db):
        # Clean up KB associations before deleting (OWUI vector store removed in Hard-Fork Lot 1)
        knowledges = await Knowledges.get_knowledges_by_file_id(id, db=db)
        for knowledge in knowledges:
            # Remove KB-file relationship
            await Knowledges.remove_file_from_knowledge_by_id(knowledge.id, id, db=db)

        linked_chat_ids = await Chats.get_chat_ids_by_file_id(id, db=db)
        result = await Files.delete_file_by_id(id, db=db)
        if result:
            try:
                await EchoStorageProvider.finalize_file_deletion(
                    file_id=id,
                    file_path=file.path,
                    user_id=file.user_id,
                    filename=file.filename,
                    linked_chat_ids=linked_chat_ids,
                    storage=Storage,
                )
            except Exception as e:
                log.exception(e)
                log.error('Error deleting files')
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Error deleting files'),
                )
            await publish_event(
                request,
                EVENTS.FILE_DELETED,
                actor=user,
                subject_id=id,
                data={'filename': file.filename},
            )
            return {'message': 'File deleted successfully'}
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error deleting file'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
