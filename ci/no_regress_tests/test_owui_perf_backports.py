# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Lot 1 : Backports OWUI #35058 et #35619 adaptés au hook ECHO Codex."""

from __future__ import annotations

import sys
import types
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest import mock

from pydantic import BaseModel

from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'VERSION').is_file())
BACKEND_DIR = REPO_ROOT / '16-docker-echo-webui' / 'backend'

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeColumn:
    """Colonne SQLAlchemy factice permettant d'inspecter les projections select(...)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return f'_FakeColumn({self.name!r})'

    def in_(self, values):
        return ('in_', self.name, tuple(values))

    def desc(self):
        return ('desc', self.name)

    def isnot(self, other):
        return ('isnot', self.name, other)

    def is_(self, other):
        return ('is_', self.name, other)

    def __eq__(self, other):
        return ('eq', self.name, other)

    def __getitem__(self, key):
        return _FakeColumn(f'{self.name}[{key!r}]')

    def as_boolean(self):
        return _FakeColumn(f'{self.name}.bool')

    def as_string(self):
        return _FakeColumn(f'{self.name}.str')


class _FakeSelect:
    """Requête SELECT factice capturant les colonnes projetées."""

    def __init__(self, *cols) -> None:
        self.columns = list(cols)
        self.filters: list[object] = []

    def filter(self, *exprs):
        self.filters.extend(exprs)
        return self

    def filter_by(self, **kwargs):
        self.filters.append(kwargs)
        return self

    def where(self, *exprs):
        self.filters.extend(exprs)
        return self

    def order_by(self, *exprs):
        return self

    def join(self, *args, **kwargs):
        return self


class _ColDescriptor:
    """Descripteur SQLAlchemy minimal exposant le nom qualifié Model.attr."""

    def __init__(self, *args, **kwargs) -> None:
        self._col: _FakeColumn | None = None

    def __set_name__(self, owner, name: str) -> None:
        self._col = _FakeColumn(f'{owner.__name__}.{name}')

    def __get__(self, instance, owner):
        if instance is None:
            return self._col
        return instance.__dict__.get(self._col.name.split('.', 1)[1] if self._col else '', None)

    def desc(self):
        return ('desc', self)


class _DummyBase:
    """Base ORM factice acceptant des kwargs quelconques à l'instanciation."""

    def __init__(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


def _build_sqlalchemy_stubs() -> dict[str, types.ModuleType]:
    """Construit des stubs SQLAlchemy légers avec suivi des colonnes SELECT."""
    sa_mod = types.ModuleType('sqlalchemy')
    for type_name in ('JSON', 'BigInteger', 'Boolean', 'String', 'Text'):
        setattr(sa_mod, type_name, type(type_name, (), {}))
    sa_mod.Column = _ColDescriptor
    sa_mod.ForeignKey = lambda *args, **kwargs: None
    sa_mod.Index = lambda *args, **kwargs: None
    sa_mod.UniqueConstraint = lambda *args, **kwargs: None
    sa_mod.select = lambda *cols: _FakeSelect(*cols)
    sa_mod.delete = lambda *args, **kwargs: _FakeSelect(*args)
    sa_mod.update = lambda *args, **kwargs: _FakeSelect(*args)
    sa_mod.and_ = lambda *args: ('and', args)
    sa_mod.or_ = lambda *args: ('or', args)
    sa_mod.exists = lambda *args: ('exists', args)
    sa_mod.text = lambda val: val
    sa_mod.func = types.SimpleNamespace(count=lambda *a: _FakeColumn('count'))

    sa_ext = types.ModuleType('sqlalchemy.ext')
    sa_asyncio = types.ModuleType('sqlalchemy.ext.asyncio')
    sa_asyncio.AsyncSession = type('AsyncSession', (), {})

    sa_orm = types.ModuleType('sqlalchemy.orm')
    sa_orm_attrs = types.ModuleType('sqlalchemy.orm.attributes')
    sa_orm_attrs.flag_modified = lambda *args, **kwargs: None

    sa_sql = types.ModuleType('sqlalchemy.sql')
    sa_sql.case = lambda *args, **kwargs: None
    sa_sql.exists = sa_mod.exists
    sa_sql_expr = types.ModuleType('sqlalchemy.sql.expression')
    sa_sql_expr.bindparam = lambda *args, **kwargs: None

    return {
        'sqlalchemy': sa_mod,
        'sqlalchemy.ext': sa_ext,
        'sqlalchemy.ext.asyncio': sa_asyncio,
        'sqlalchemy.orm': sa_orm,
        'sqlalchemy.orm.attributes': sa_orm_attrs,
        'sqlalchemy.sql': sa_sql,
        'sqlalchemy.sql.expression': sa_sql_expr,
    }


from _test_stubs import load_module_with_stubs as _shared_load_module_with_stubs  # noqa: E402


def _load_module_with_stubs(mod_name: str, file_path: Path, stubs: dict[str, types.ModuleType]):
    """Charge un module Python en isolant ses dépendances stubbées dans sys.modules."""
    return _shared_load_module_with_stubs(
        mod_name,
        file_path,
        {**_build_sqlalchemy_stubs(), **stubs},
        include_sqlalchemy_stubs=False,
    )


def _make_base_owui_stubs(db_context_fn) -> dict[str, types.ModuleType]:
    """Construit le socle minimal de stubs open_webui.*."""
    owui_pkg = types.ModuleType('open_webui')
    internal_pkg = types.ModuleType('open_webui.internal')
    db_stub = types.ModuleType('open_webui.internal.db')
    db_stub.Base = _DummyBase
    db_stub.JSONField = object
    db_stub.async_engine = None
    db_stub.get_async_db = db_context_fn
    db_stub.get_async_db_context = db_context_fn

    async def _get_async_session():
        yield object()

    db_stub.get_async_session = _get_async_session

    utils_pkg = types.ModuleType('open_webui.utils')
    misc_stub = types.ModuleType('open_webui.utils.misc')
    misc_stub.sanitize_metadata = lambda v: v
    misc_stub.get_output_text = lambda *a, **kw: ''
    misc_stub.sanitize_data_for_db = lambda v: v
    misc_stub.sanitize_text_for_db = lambda v: v or ''
    misc_stub.get_message_list = lambda *a, **kw: []

    return {
        'open_webui': owui_pkg,
        'open_webui.internal': internal_pkg,
        'open_webui.internal.db': db_stub,
        'open_webui.utils': utils_pkg,
        'open_webui.utils.misc': misc_stub,
    }


def _load_files_model():
    """Charge models/files.py avec stubs légers."""
    @asynccontextmanager
    async def _db_ctx(db=None):
        yield db

    return _load_module_with_stubs(
        'echo_test_lot1_models_files',
        BACKEND_DIR / 'open_webui' / 'models' / 'files.py',
        _make_base_owui_stubs(_db_ctx),
    )


def _load_access_control_files(files_model_mod):
    """Charge utils/access_control/files.py avec stubs légers."""
    models_pkg = types.ModuleType('open_webui.models')
    access_grants_stub = types.ModuleType('open_webui.models.access_grants')
    access_grants_stub.AccessGrants = types.SimpleNamespace()
    channels_stub = types.ModuleType('open_webui.models.channels')
    channels_stub.Channels = types.SimpleNamespace()
    chats_stub = types.ModuleType('open_webui.models.chats')
    chats_stub.Chats = types.SimpleNamespace()
    folders_stub = types.ModuleType('open_webui.models.folders')
    folders_stub.FolderModel = type('FolderModel', (), {})
    groups_stub = types.ModuleType('open_webui.models.groups')
    groups_stub.Groups = types.SimpleNamespace()
    knowledge_stub = types.ModuleType('open_webui.models.knowledge')
    knowledge_stub.Knowledges = types.SimpleNamespace()
    models_stub = types.ModuleType('open_webui.models.models')
    models_stub.Models = types.SimpleNamespace()
    notes_stub = types.ModuleType('open_webui.models.notes')
    notes_stub.NoteModel = type('NoteModel', (), {})
    notes_stub.Notes = types.SimpleNamespace()
    notes_stub.get_note_files = lambda *a, **kw: []
    users_stub = types.ModuleType('open_webui.models.users')
    users_stub.UserModel = type('UserModel', (), {})
    users_stub.Users = types.SimpleNamespace()

    ac_pkg = types.ModuleType('open_webui.utils.access_control')

    return _load_module_with_stubs(
        'echo_test_lot1_ac_files',
        BACKEND_DIR / 'open_webui' / 'utils' / 'access_control' / 'files.py',
        {
            'open_webui.models': models_pkg,
            'open_webui.models.access_grants': access_grants_stub,
            'open_webui.models.channels': channels_stub,
            'open_webui.models.chats': chats_stub,
            'open_webui.models.files': files_model_mod,
            'open_webui.models.folders': folders_stub,
            'open_webui.models.groups': groups_stub,
            'open_webui.models.knowledge': knowledge_stub,
            'open_webui.models.models': models_stub,
            'open_webui.models.notes': notes_stub,
            'open_webui.models.users': users_stub,
            'open_webui.utils.access_control': ac_pkg,
        },
    )


def _load_chats_model():
    """Charge models/chats.py avec stubs légers."""
    @asynccontextmanager
    async def _db_ctx(db=None):
        yield db

    stubs = _make_base_owui_stubs(_db_ctx)
    env_stub = types.ModuleType('open_webui.env')
    env_stub.ENABLE_ADMIN_CHAT_ACCESS = False

    models_pkg = types.ModuleType('open_webui.models')
    chat_views_stub = types.ModuleType('open_webui.models.chat_views')
    chat_views_stub.ChatViewState = type('ChatViewState', (), {})
    notifications_stub = types.ModuleType('open_webui.models.notifications')
    notifications_stub.emit_changes = lambda *a, **kw: None
    comments_stub = types.ModuleType('open_webui.models.comments')
    comments_stub.delete_resource_comments = lambda *a, **kw: None
    access_grants_stub = types.ModuleType('open_webui.models.access_grants')
    access_grants_stub.AccessGrants = types.SimpleNamespace()
    automations_stub = types.ModuleType('open_webui.models.automations')
    automations_stub.AutomationRun = type('AutomationRun', (), {})
    chat_messages_stub = types.ModuleType('open_webui.models.chat_messages')
    chat_messages_stub.ChatMessage = type('ChatMessage', (), {})
    chat_messages_stub.ChatMessages = types.SimpleNamespace()
    folders_stub = types.ModuleType('open_webui.models.folders')
    folders_stub.Folders = types.SimpleNamespace()
    tags_stub = types.ModuleType('open_webui.models.tags')
    tags_stub.Tag = type('Tag', (), {})
    tags_stub.TagModel = type('TagModel', (), {})
    tags_stub.Tags = types.SimpleNamespace()

    stubs.update(
        {
            'open_webui.env': env_stub,
            'open_webui.models': models_pkg,
            'open_webui.models.chat_views': chat_views_stub,
            'open_webui.models.notifications': notifications_stub,
            'open_webui.models.comments': comments_stub,
            'open_webui.models.access_grants': access_grants_stub,
            'open_webui.models.automations': automations_stub,
            'open_webui.models.chat_messages': chat_messages_stub,
            'open_webui.models.folders': folders_stub,
            'open_webui.models.tags': tags_stub,
        }
    )
    return _load_module_with_stubs(
        'echo_test_lot1_models_chats',
        BACKEND_DIR / 'open_webui' / 'models' / 'chats.py',
        stubs,
    )


def _load_chats_router():
    """Charge routers/chats.py avec stubs légers."""
    @asynccontextmanager
    async def _db_ctx(db=None):
        yield db

    stubs = _make_base_owui_stubs(_db_ctx)
    config_stub = types.ModuleType('open_webui.config')
    config_stub.CONTEXT_COMPACTION_RETENTION_PERCENTAGE = 50
    config_stub.CONTEXT_COMPACTION_TOKEN_THRESHOLD = 100000
    config_stub.ENABLE_ADMIN_CHAT_ACCESS = False
    config_stub.ENABLE_ADMIN_EXPORT = True

    constants_stub = types.ModuleType('open_webui.constants')
    constants_stub.ERROR_MESSAGES = types.SimpleNamespace(
        ACCESS_PROHIBITED='access_prohibited',
        DEFAULT=lambda msg='error': msg,
    )

    events_stub = types.ModuleType('open_webui.events')
    events_stub.EVENTS = types.SimpleNamespace(CHAT_DELETED_ALL='chat_deleted_all')
    events_stub.publish_event = mock.AsyncMock()

    models_pkg = types.ModuleType('open_webui.models')
    access_grants_stub = types.ModuleType('open_webui.models.access_grants')
    access_grants_stub.AccessGrants = types.SimpleNamespace()
    chat_messages_stub = types.ModuleType('open_webui.models.chat_messages')
    chat_messages_stub.ChatMessages = types.SimpleNamespace()
    chat_views_stub = types.ModuleType('open_webui.models.chat_views')
    chat_views_stub.ChatViewStateForm = type('ChatViewStateForm', (BaseModel,), {})
    chat_views_stub.ChatViewStates = types.SimpleNamespace()
    chats_stub = types.ModuleType('open_webui.models.chats')
    for sym in (
        'AggregateChatStats',
        'Chat',
        'ChatBody',
        'ChatForm',
        'ChatHistoryStats',
        'ChatImportForm',
        'ChatResponse',
        'ChatsImportForm',
        'ChatStatsExport',
        'ChatTitleIdResponse',
        'ChatUsageStatsListResponse',
        'MessageStats',
    ):
        setattr(chats_stub, sym, type(sym, (BaseModel,), {}))
    chats_stub.Chats = types.SimpleNamespace()
    config_model_stub = types.ModuleType('open_webui.models.config')
    config_model_stub.Config = types.SimpleNamespace(get=mock.AsyncMock(return_value={}))
    folders_stub = types.ModuleType('open_webui.models.folders')
    folders_stub.Folders = types.SimpleNamespace()
    shared_chats_stub = types.ModuleType('open_webui.models.shared_chats')
    shared_chats_stub.ChatShareMode = str
    shared_chats_stub.ShareChatForm = type('ShareChatForm', (BaseModel,), {})
    shared_chats_stub.SharedChatResponse = type('SharedChatResponse', (BaseModel,), {})
    shared_chats_stub.SharedChats = types.SimpleNamespace()
    tags_stub = types.ModuleType('open_webui.models.tags')
    tags_stub.TagModel = type('TagModel', (BaseModel,), {})
    tags_stub.Tags = types.SimpleNamespace()
    users_stub = types.ModuleType('open_webui.models.users')
    users_stub.UserModel = type('UserModel', (BaseModel,), {})

    socket_pkg = types.ModuleType('open_webui.socket')
    socket_main_stub = types.ModuleType('open_webui.socket.main')
    socket_main_stub.get_event_emitter = lambda *a, **kw: None

    tasks_stub = types.ModuleType('open_webui.tasks')
    tasks_stub.get_response_streams_by_chat_id = mock.AsyncMock(return_value=[])
    tasks_stub.has_active_tasks = mock.AsyncMock(return_value=False)
    tasks_stub.stop_item_tasks = mock.AsyncMock()

    ac_pkg = types.ModuleType('open_webui.utils.access_control')
    ac_pkg.has_permission = mock.AsyncMock(return_value=True)
    ac_pkg.validate_access_grants = lambda *a, **kw: None
    ac_folders_stub = types.ModuleType('open_webui.utils.access_control.folders')
    ac_folders_stub.has_chat_move_access = mock.AsyncMock(return_value=True)
    ac_folders_stub.has_folder_write_access = mock.AsyncMock(return_value=True)

    auth_stub = types.ModuleType('open_webui.utils.auth')
    auth_stub.bearer_security = lambda: None
    auth_stub.get_admin_user = lambda: None
    auth_stub.get_current_user = lambda: None
    auth_stub.get_verified_user = lambda: None

    chat_fork_stub = types.ModuleType('open_webui.utils.chat_fork')
    chat_fork_stub.build_fork_history = lambda *a, **kw: {}
    json_codec_stub = types.ModuleType('open_webui.utils.json_codec')
    json_codec_stub.JSONCodec = types.SimpleNamespace()
    models_util_stub = types.ModuleType('open_webui.utils.models')
    models_util_stub.get_all_models = mock.AsyncMock(return_value=[])
    tool_perm_stub = types.ModuleType('open_webui.utils.tool_permissions')
    tool_perm_stub.DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT = ''
    tool_perm_stub.get_tool_permissions_auto_config = lambda *a, **kw: {}
    tool_search_stub = types.ModuleType('open_webui.utils.tool_search')
    tool_search_stub.DEFAULT_TOOL_SEARCH_DECISIONS_PROMPT = ''
    tool_search_stub.validate_decisions_config = lambda *a, **kw: None

    stubs.update(
        {
            'open_webui.config': config_stub,
            'open_webui.constants': constants_stub,
            'open_webui.events': events_stub,
            'open_webui.models': models_pkg,
            'open_webui.models.access_grants': access_grants_stub,
            'open_webui.models.chat_messages': chat_messages_stub,
            'open_webui.models.chat_views': chat_views_stub,
            'open_webui.models.chats': chats_stub,
            'open_webui.models.config': config_model_stub,
            'open_webui.models.folders': folders_stub,
            'open_webui.models.shared_chats': shared_chats_stub,
            'open_webui.models.tags': tags_stub,
            'open_webui.models.users': users_stub,
            'open_webui.socket': socket_pkg,
            'open_webui.socket.main': socket_main_stub,
            'open_webui.tasks': tasks_stub,
            'open_webui.utils.access_control': ac_pkg,
            'open_webui.utils.access_control.folders': ac_folders_stub,
            'open_webui.utils.auth': auth_stub,
            'open_webui.utils.chat_fork': chat_fork_stub,
            'open_webui.utils.json_codec': json_codec_stub,
            'open_webui.utils.models': models_util_stub,
            'open_webui.utils.tool_permissions': tool_perm_stub,
            'open_webui.utils.tool_search': tool_search_stub,
        }
    )
    return _load_module_with_stubs(
        'echo_test_lot1_routers_chats',
        BACKEND_DIR / 'open_webui' / 'routers' / 'chats.py',
        stubs,
    )


def _load_folders_router():
    """Charge routers/folders.py avec stubs légers."""
    @asynccontextmanager
    async def _db_ctx(db=None):
        yield db

    stubs = _make_base_owui_stubs(_db_ctx)
    config_stub = types.ModuleType('open_webui.config')
    config_stub.UPLOAD_DIR = '/tmp'

    constants_stub = types.ModuleType('open_webui.constants')
    constants_stub.ERROR_MESSAGES = types.SimpleNamespace(
        ACCESS_PROHIBITED='access_prohibited',
        NOT_FOUND='not_found',
        DEFAULT=lambda msg='error': msg,
    )

    events_stub = types.ModuleType('open_webui.events')
    events_stub.EVENTS = types.SimpleNamespace(FOLDER_DELETED='folder_deleted')
    events_stub.publish_event = mock.AsyncMock()

    models_pkg = types.ModuleType('open_webui.models')
    access_grants_stub = types.ModuleType('open_webui.models.access_grants')
    access_grants_stub.AccessGrants = types.SimpleNamespace(revoke_all_access=mock.AsyncMock())
    automations_stub = types.ModuleType('open_webui.models.automations')
    automations_stub.Automations = types.SimpleNamespace(clear_folder_ids=mock.AsyncMock())
    chat_messages_stub = types.ModuleType('open_webui.models.chat_messages')
    chat_messages_stub.ChatMessages = types.SimpleNamespace()
    chats_stub = types.ModuleType('open_webui.models.chats')
    chats_stub.Chats = types.SimpleNamespace()
    config_model_stub = types.ModuleType('open_webui.models.config')
    config_model_stub.Config = types.SimpleNamespace(
        get=mock.AsyncMock(return_value={}),
        get_many=mock.AsyncMock(return_value={'folders.enable': True}),
    )
    folders_stub = types.ModuleType('open_webui.models.folders')
    for sym in ('FolderForm', 'FolderModel', 'FolderNameIdResponse', 'FolderUpdateForm'):
        setattr(folders_stub, sym, type(sym, (BaseModel,), {}))
    folders_stub.Folders = types.SimpleNamespace()
    groups_stub = types.ModuleType('open_webui.models.groups')
    groups_stub.Groups = types.SimpleNamespace()
    shared_chats_stub = types.ModuleType('open_webui.models.shared_chats')
    shared_chats_stub.ChatShareMode = str
    users_stub = types.ModuleType('open_webui.models.users')
    users_stub.Users = types.SimpleNamespace()

    tasks_stub = types.ModuleType('open_webui.tasks')
    tasks_stub.has_active_tasks = mock.AsyncMock(return_value=False)
    tasks_stub.stop_item_tasks = mock.AsyncMock()

    ac_pkg = types.ModuleType('open_webui.utils.access_control')
    ac_pkg.has_permission = mock.AsyncMock(return_value=True)
    ac_pkg.validate_access_grants = lambda *a, **kw: None
    ac_files_stub = types.ModuleType('open_webui.utils.access_control.files')
    ac_files_stub.can_read_all_folder_files = mock.AsyncMock(return_value=True)
    ac_files_stub.get_accessible_folder_files = mock.AsyncMock(return_value=[])
    ac_files_stub.get_owner_accessible_folder_files = mock.AsyncMock(return_value=[])
    ac_folders_stub = types.ModuleType('open_webui.utils.access_control.folders')
    ac_folders_stub.has_folder_access = mock.AsyncMock(return_value=True)

    auth_stub = types.ModuleType('open_webui.utils.auth')
    auth_stub.get_admin_user = lambda: None
    auth_stub.get_verified_user = lambda: None

    stubs.update(
        {
            'open_webui.config': config_stub,
            'open_webui.constants': constants_stub,
            'open_webui.events': events_stub,
            'open_webui.models': models_pkg,
            'open_webui.models.access_grants': access_grants_stub,
            'open_webui.models.automations': automations_stub,
            'open_webui.models.chat_messages': chat_messages_stub,
            'open_webui.models.chats': chats_stub,
            'open_webui.models.config': config_model_stub,
            'open_webui.models.folders': folders_stub,
            'open_webui.models.groups': groups_stub,
            'open_webui.models.shared_chats': shared_chats_stub,
            'open_webui.models.users': users_stub,
            'open_webui.tasks': tasks_stub,
            'open_webui.utils.access_control': ac_pkg,
            'open_webui.utils.access_control.files': ac_files_stub,
            'open_webui.utils.access_control.folders': ac_folders_stub,
            'open_webui.utils.auth': auth_stub,
        }
    )
    return _load_module_with_stubs(
        'echo_test_lot1_routers_folders',
        BACKEND_DIR / 'open_webui' / 'routers' / 'folders.py',
        stubs,
    )


class TestFilesProjections(unittest.IsolatedAsyncioTestCase):
    """Vérifie que les projections légères de Files n'extraient pas File.data."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.files_mod = _load_files_model()
        cls.ac_files_mod = _load_access_control_files(cls.files_mod)

    async def test_get_owner_ids_by_file_ids_projects_only_id_and_user_id(self) -> None:
        executed_stmts = []
        fake_result = types.SimpleNamespace(all=lambda: [('f1', 'u1'), ('f2', 'u2')])

        async def _execute(stmt):
            executed_stmts.append(stmt)
            return fake_result

        db = types.SimpleNamespace(execute=_execute)
        empty = await self.files_mod.Files.get_owner_ids_by_file_ids([], db=db)
        self.assertEqual(empty, {})
        self.assertEqual(len(executed_stmts), 0)

        owners = await self.files_mod.Files.get_owner_ids_by_file_ids(['f1', 'f2'], db=db)
        self.assertEqual(owners, {'f1': 'u1', 'f2': 'u2'})
        self.assertEqual(len(executed_stmts), 1)
        col_names = [col.name for col in executed_stmts[0].columns]
        self.assertEqual(col_names, ['File.id', 'File.user_id'])
        self.assertNotIn('File.data', col_names)

    async def test_get_file_link_infos_by_ids_excludes_file_data(self) -> None:
        executed_stmts = []
        row1 = types.SimpleNamespace(
            id='f1',
            user_id='u1',
            path='/vault/f1.txt',
            filename='f1.txt',
            meta={'content_type': 'text/plain'},
        )
        fake_result = types.SimpleNamespace(all=lambda: [row1])

        async def _execute(stmt):
            executed_stmts.append(stmt)
            return fake_result

        db = types.SimpleNamespace(execute=_execute)
        empty = await self.files_mod.Files.get_file_link_infos_by_ids([], db=db)
        self.assertEqual(empty, {})
        self.assertEqual(len(executed_stmts), 0)

        infos = await self.files_mod.Files.get_file_link_infos_by_ids(['f1'], db=db)
        self.assertEqual(infos, {'f1': row1})
        col_names = [col.name for col in executed_stmts[0].columns]
        self.assertEqual(
            col_names,
            ['File.id', 'File.user_id', 'File.path', 'File.filename', 'File.meta'],
        )
        self.assertNotIn('File.data', col_names)

    async def test_has_access_to_file_uses_owner_lookup_without_get_file_by_id(self) -> None:
        user = types.SimpleNamespace(id='u_owner', role='user')
        with (
            mock.patch.object(
                self.ac_files_mod.Files,
                'get_owner_ids_by_file_ids',
                new=mock.AsyncMock(return_value={'f1': 'u_owner'}),
            ) as mock_owners,
            mock.patch.object(
                self.ac_files_mod.Files,
                'get_file_by_id',
                new=mock.AsyncMock(side_effect=AssertionError('get_file_by_id ne doit pas être appelé')),
            ),
        ):
            allowed = await self.ac_files_mod.has_access_to_file('f1', 'read', user)
        self.assertTrue(allowed)
        mock_owners.assert_awaited_once_with(['f1'], db=None)


class TestInsertChatFilesBackport(unittest.IsolatedAsyncioTestCase):
    """Vérifie insert_chat_files sans get_file_by_id avec préservation du hook ECHO Codex."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chats_mod = _load_chats_model()

    async def test_insert_chat_files_uses_link_infos_and_preserves_echo_hook(self) -> None:
        file_info = types.SimpleNamespace(
            id='file_1',
            user_id='u_owner',
            path='/opt/ECHO/uploads/file_1.pdf',
            filename='rapport.pdf',
            meta={'content_type': 'application/pdf'},
        )
        denied_info = types.SimpleNamespace(
            id='file_2',
            user_id='other_user',
            path='/opt/ECHO/uploads/file_2.txt',
            filename='secret.txt',
            meta={'content_type': 'text/plain'},
        )

        existing_result = types.SimpleNamespace(scalars=lambda: types.SimpleNamespace(all=lambda: []))
        fake_session = types.SimpleNamespace(
            execute=mock.AsyncMock(return_value=existing_result),
            add_all=mock.MagicMock(),
            commit=mock.AsyncMock(),
        )

        @asynccontextmanager
        async def _db_ctx(db=None):
            yield fake_session

        users_stub = types.ModuleType('open_webui.models.users')
        users_stub.Users = types.SimpleNamespace(
            get_user_by_id=mock.AsyncMock(return_value=types.SimpleNamespace(id='u_owner', role='user'))
        )
        files_stub = types.ModuleType('open_webui.models.files')
        files_stub.Files = types.SimpleNamespace(
            get_file_link_infos_by_ids=mock.AsyncMock(return_value={'file_1': file_info, 'file_2': denied_info}),
            get_file_by_id=mock.AsyncMock(side_effect=AssertionError('get_file_by_id interdit')),
        )
        ac_files_stub = types.ModuleType('open_webui.utils.access_control.files')
        ac_files_stub.has_access_to_file = mock.AsyncMock(return_value=False)

        echo_pkg = types.ModuleType('open_webui.echo')
        echo_storage_stub = types.ModuleType('open_webui.echo.storage')
        link_mock = mock.MagicMock()
        echo_storage_stub.EchoStorageProvider = types.SimpleNamespace(link_existing_file_to_chat=link_mock)

        injected = {
            'open_webui.models.users': users_stub,
            'open_webui.models.files': files_stub,
            'open_webui.utils.access_control.files': ac_files_stub,
            'open_webui.echo': echo_pkg,
            'open_webui.echo.storage': echo_storage_stub,
        }
        with (
            mock.patch.object(self.chats_mod, 'get_async_db_context', _db_ctx),
            mock.patch.dict(sys.modules, injected),
        ):
            res = await self.chats_mod.Chats.insert_chat_files(
                chat_id='chat_1',
                message_id='msg_1',
                file_ids=['file_1', 'file_2'],
                user_id='u_owner',
            )

        self.assertIsNotNone(res)
        self.assertEqual([item.file_id for item in res], ['file_1'])
        files_stub.Files.get_file_link_infos_by_ids.assert_awaited_once()
        call_args, call_kwargs = files_stub.Files.get_file_link_infos_by_ids.await_args
        self.assertEqual(set(call_args[0]), {'file_1', 'file_2'})
        self.assertEqual(call_kwargs, {'db': None})
        link_mock.assert_called_once_with(
            'u_owner',
            'chat_1',
            'file_1',
            '/opt/ECHO/uploads/file_1.pdf',
            'rapport.pdf',
            'application/pdf',
            'msg_1',
        )


class TestDeleteStopsTasksBackport(unittest.IsolatedAsyncioTestCase):
    """Vérifie l'arrêt des tâches actives lors de delete_all_user_chats et delete_folder_by_id."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chats_router_mod = _load_chats_router()
        cls.folders_router_mod = _load_folders_router()

    async def test_delete_all_user_chats_stops_item_tasks(self) -> None:
        redis_sentinel = object()
        request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=redis_sentinel)))
        user = types.SimpleNamespace(id='u1', role='user')
        stop_mock = mock.AsyncMock()

        with (
            mock.patch.object(self.chats_router_mod, 'has_permission', new=mock.AsyncMock(return_value=True)),
            mock.patch.object(self.chats_router_mod, 'stop_item_tasks', new=stop_mock),
            mock.patch.object(self.chats_router_mod, 'publish_event', new=mock.AsyncMock()),
            mock.patch.object(
                self.chats_router_mod.Tags,
                'get_tags_by_user_id',
                new=mock.AsyncMock(return_value=[]),
                create=True,
            ),
            mock.patch.object(
                self.chats_router_mod.Chats,
                'get_chat_ids_by_user_id',
                new=mock.AsyncMock(return_value=['c1', 'c2']),
                create=True,
            ),
            mock.patch.object(
                self.chats_router_mod.Chats,
                'delete_chats_by_user_id',
                new=mock.AsyncMock(return_value=True),
                create=True,
            ),
            mock.patch.object(
                self.chats_router_mod.Chats,
                'delete_orphan_tags_for_user',
                new=mock.AsyncMock(),
                create=True,
            ),
        ):
            ok = await self.chats_router_mod.delete_all_user_chats(request=request, user=user, db=None)

        self.assertTrue(ok)
        self.assertEqual(
            stop_mock.await_args_list,
            [mock.call(redis_sentinel, 'c1'), mock.call(redis_sentinel, 'c2')],
        )

    async def test_delete_folder_by_id_stops_chats_and_internal_children(self) -> None:
        redis_sentinel = object()
        request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=redis_sentinel)))
        user = types.SimpleNamespace(id='u1', role='user')
        folder_obj = types.SimpleNamespace(id='fld_1', user_id='u1')
        stop_mock = mock.AsyncMock()

        async def _children_for(chat_id: str, owner_id: str):
            return ['c1_child_1', 'c1_child_2'] if chat_id == 'c1' else []

        with (
            mock.patch.object(
                self.folders_router_mod, 'check_folders_permission', new=mock.AsyncMock(return_value=None)
            ),
            mock.patch.object(self.folders_router_mod, 'has_permission', new=mock.AsyncMock(return_value=True)),
            mock.patch.object(self.folders_router_mod, 'stop_item_tasks', new=stop_mock),
            mock.patch.object(self.folders_router_mod, 'publish_event', new=mock.AsyncMock()),
            mock.patch.object(
                self.folders_router_mod.Folders,
                'get_folder_by_id_and_user_id',
                new=mock.AsyncMock(return_value=folder_obj),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Folders,
                'get_folder_ids_by_id_and_user_id_in_subtree',
                new=mock.AsyncMock(return_value=['fld_1']),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Folders,
                'delete_folder_by_id_and_user_id',
                new=mock.AsyncMock(return_value=['fld_1']),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Folders,
                'get_folders_by_parent_id_and_user_id',
                new=mock.AsyncMock(return_value=[]),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Chats,
                'count_chats_by_folder_ids_and_user_id',
                new=mock.AsyncMock(return_value=2),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Chats,
                'get_chat_ids_by_user_id_and_folder_id',
                new=mock.AsyncMock(return_value=['c1', 'c2']),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Chats,
                'get_internal_chat_ids_by_parent_id',
                new=mock.AsyncMock(side_effect=_children_for),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Chats,
                'delete_chats_by_user_id_and_folder_id',
                new=mock.AsyncMock(return_value=True),
                create=True,
            ),
            mock.patch.object(
                self.folders_router_mod.Chats,
                'move_chats_by_folder_id',
                new=mock.AsyncMock(),
                create=True,
            ),
        ):
            ok = await self.folders_router_mod.delete_folder_by_id(
                request=request,
                id='fld_1',
                delete_contents=True,
                user=user,
                db=None,
            )

        self.assertTrue(ok)
        self.assertEqual(
            stop_mock.await_args_list,
            [
                mock.call(redis_sentinel, 'c1'),
                mock.call(redis_sentinel, 'c1_child_1'),
                mock.call(redis_sentinel, 'c1_child_2'),
                mock.call(redis_sentinel, 'c2'),
            ],
        )


if __name__ == '__main__':
    unittest.main()
