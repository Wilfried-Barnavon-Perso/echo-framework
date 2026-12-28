# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration pour la persistance des interactions Socket.IO et le protocole de statut UI à 3 clés (EchoEvents)."""

from __future__ import annotations

import ast
import asyncio
import copy
import importlib.util
import itertools
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
FRONTEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "src" / "lib" / "components"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_constants  # noqa: E402
import echo_events  # noqa: E402
from echo_events import EchoEvents  # noqa: E402

SOCKET_MAIN_PATH = BACKEND_DIR / "open_webui" / "socket" / "main.py"
MIDDLEWARE_PATH = BACKEND_DIR / "open_webui" / "utils" / "middleware.py"

_ISOLATION_GUARD = ModuleIsolationGuard()
_TMP_DATA_DIR: str | None = None
_ENV_SNAPSHOT: dict[str, str] = {}
_SYS_PATH_SNAPSHOT: list[str] = []
_SYS_MODULES_SNAPSHOT: dict[str, types.ModuleType] = {}

socket_main: Any = None
chat_messages_mod: Any = None


class _FakeSocketManager:
    """Simule sio.manager.callbacks (avec compteur clé 0) et sio.manager.rooms."""

    def __init__(self) -> None:
        self.callbacks: dict[str, dict[Any, Any]] = {}
        self.rooms: dict[str, dict[str, Any]] = {}

    def register_callback(self, sid: str, cb: Any) -> int:
        sid_map = self.callbacks.setdefault(sid, {0: itertools.count(1)})
        if 0 not in sid_map:
            sid_map[0] = itertools.count(1)
        ack_id = next(sid_map[0])
        sid_map[ack_id] = cb
        return ack_id


class _FakeSioServer:
    """Serveur Socket.IO minimal fidèle au protocole ACK de python-socketio."""

    def __init__(self) -> None:
        self.manager = _FakeSocketManager()
        self.emitted: list[dict[str, Any]] = []
        self._interaction_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def event(self, fn: Any = None, *args: Any, **kwargs: Any) -> Any:
        return fn if fn is not None else (lambda f: f)

    def on(self, *args: Any, **kwargs: Any) -> Any:
        return lambda f: f

    async def enter_room(self, sid: str, room: str, namespace: str = "/") -> None:
        ns_rooms = self.manager.rooms.setdefault(namespace, {})
        ns_rooms.setdefault(room, {})[sid] = sid

    async def leave_room(self, sid: str, room: str, namespace: str = "/") -> None:
        ns_rooms = self.manager.rooms.get(namespace, {})
        if room in ns_rooms:
            ns_rooms[room].pop(sid, None)

    async def emit(
        self,
        event_name: str,
        payload: Any = None,
        to: str | None = None,
        room: str | None = None,
        callback: Any = None,
        **kwargs: Any,
    ) -> None:
        ack_id: int | None = None
        if callback is not None and to is not None:
            ack_id = self.manager.register_callback(to, callback)
        record = {
            "event": event_name,
            "payload": copy.deepcopy(payload),
            "to": to,
            "room": room,
            "ack_id": ack_id,
            "callback": callback,
        }
        self.emitted.append(record)
        if callback is not None:
            self._interaction_queue.put_nowait(record)

    async def next_interaction_call(self) -> dict[str, Any]:
        return await self._interaction_queue.get()

    def trigger_ack(self, sid: str, ack_id: int, *ack_args: Any) -> None:
        sid_map = self.manager.callbacks.get(sid) or {}
        cb = sid_map.pop(ack_id, None)
        if cb is not None:
            cb(*ack_args)


class _EmptyDBResult:
    def all(self) -> list[Any]:
        return []


class _EmptyAsyncSession:
    async def execute(self, *args: Any, **kwargs: Any) -> _EmptyDBResult:
        return _EmptyDBResult()


@asynccontextmanager
async def _empty_async_db_context(db: Any = None):
    yield db if db is not None else _EmptyAsyncSession()


def _install_fallback_stubs_and_load() -> tuple[Any, Any]:
    """Charge les vrais fichiers chat_messages.py et socket/main.py si l'hôte n'a pas toutes les deps Docker."""
    for pkg_name in (
        "open_webui",
        "open_webui.models",
        "open_webui.socket",
        "open_webui.utils",
        "open_webui.utils.access_control",
        "open_webui.internal",
    ):
        if pkg_name not in sys.modules:
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = [str(BACKEND_DIR / pkg_name.replace(".", "/"))]  # type: ignore[attr-defined]
            sys.modules[pkg_name] = pkg

    if "socketio" not in sys.modules:
        sio_mod = types.ModuleType("socketio")
        sio_mod.AsyncServer = lambda *a, **kw: _FakeSioServer()  # type: ignore[attr-defined]
        sio_mod.ASGIApp = lambda *a, **kw: SimpleNamespace()  # type: ignore[attr-defined]
        sio_mod.exceptions = SimpleNamespace(TimeoutError=TimeoutError)  # type: ignore[attr-defined]
        sys.modules["socketio"] = sio_mod
        pkt_mod = types.ModuleType("socketio.packet")
        pkt_mod.Packet = object  # type: ignore[attr-defined]
        sys.modules["socketio.packet"] = pkt_mod

    if "redis" not in sys.modules:
        redis_mod = types.ModuleType("redis")
        redis_exc = types.ModuleType("redis.exceptions")
        redis_exc.RedisError = Exception  # type: ignore[attr-defined]
        sys.modules["redis"] = redis_mod
        sys.modules["redis.exceptions"] = redis_exc

    def _stub(name: str, **attrs: Any) -> types.ModuleType:
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    _stub("open_webui.config", CORS_ALLOW_ORIGIN=["*"])
    _stub(
        "open_webui.env",
        ENABLE_WEBSOCKET_SUPPORT=True,
        GLOBAL_LOG_LEVEL="WARNING",
        REDIS_KEY_PREFIX="owui_test",
        WEBSOCKET_EVENT_CALLER_TIMEOUT=None,
        WEBSOCKET_HEARTBEAT_INTERVAL=30,
        WEBSOCKET_MANAGER="",
        WEBSOCKET_REDIS_CLUSTER=False,
        WEBSOCKET_REDIS_LOCK_TIMEOUT=10,
        WEBSOCKET_REDIS_OPTIONS={},
        WEBSOCKET_REDIS_ROOM_CHANNELS=False,
        WEBSOCKET_REDIS_URL="",
        WEBSOCKET_SENTINEL_HOSTS=[],
        WEBSOCKET_SENTINEL_PORT=26379,
        WEBSOCKET_SERVER_ENGINEIO_LOGGING=False,
        WEBSOCKET_SERVER_LOGGING=False,
        WEBSOCKET_SERVER_PING_INTERVAL=25,
        WEBSOCKET_SERVER_PING_TIMEOUT=20,
    )
    _stub("open_webui.models.access_grants", AccessGrants=SimpleNamespace())
    _stub("open_webui.models.channels", Channels=SimpleNamespace())
    _stub("open_webui.models.chats", Chats=SimpleNamespace())
    _stub("open_webui.models.config", Config=SimpleNamespace(get=mock.AsyncMock(return_value={})))
    _stub("open_webui.models.folders", Folders=SimpleNamespace())
    _stub(
        "open_webui.models.notes",
        Notes=SimpleNamespace(),
        NoteUpdateForm=object,
        document_page=lambda *a, **kw: None,
        get_content_files=lambda *a, **kw: [],
        get_page=lambda *a, **kw: None,
        normalize_pages=lambda *a, **kw: [],
    )
    _stub("open_webui.models.users", UserNameResponse=object, Users=SimpleNamespace())
    _stub(
        "open_webui.socket.encryption",
        Relay=lambda *a, **kw: SimpleNamespace(disconnect=mock.AsyncMock(), sweep=mock.AsyncMock()),
    )
    _stub("open_webui.socket.redis_room_channels", AsyncRedisRoomChannelManager=object)
    _stub(
        "open_webui.socket.utils",
        SOCKET_EVENT_LOCKS={},
        CachedRedisDict=dict,
        RedisDict=dict,
        RedisLock=object,
        YdocManager=lambda *a, **kw: SimpleNamespace(
            remove_user_from_all_documents=mock.AsyncMock(return_value=[]),
            lock=lambda *_a, **_kw: _empty_async_db_context(),
            remove_user=mock.AsyncMock(),
        ),
    )
    _stub(
        "open_webui.socket.comments",
        register_comment_events=lambda *a, **kw: None,
        revalidate_comment_subscription=mock.AsyncMock(),
    )
    _stub(
        "open_webui.tasks",
        REDIS_PUBSUB_MAX_RECONNECT_INTERVAL=60,
        REDIS_PUBSUB_RECONNECT_INTERVAL=1,
        cleanup_task=mock.AsyncMock(),
        create_task=mock.AsyncMock(),
        has_active_tasks=mock.AsyncMock(return_value=False),
        stop_item_tasks=mock.AsyncMock(),
    )
    _stub("open_webui.utils.access_control", has_permission=mock.AsyncMock(return_value=True))
    _stub("open_webui.utils.access_control.files", has_access_to_note_files=mock.AsyncMock(return_value=True))
    _stub("open_webui.utils.auth", get_verified_user_by_token=mock.AsyncMock(return_value=None))
    _stub("open_webui.utils.chat", get_temporary_chat=mock.AsyncMock(return_value=None))
    _stub(
        "open_webui.utils.chat_id",
        is_temporary_chat_id=lambda cid: isinstance(cid, str) and cid.startswith("local:"),
        is_saved_chat_id=lambda cid: (
            isinstance(cid, str) and bool(cid) and not cid.startswith("local:") and not cid.startswith("channel:")
        ),
    )
    _stub("open_webui.utils.json_codec", SOCKETIO_JSON=None, JSONCodec=object, dumps_bytes=lambda _x: b"{}")
    _stub("open_webui.utils.misc", get_output_text=lambda _x: "", has_pending_tool_approval=lambda _x: False)
    _stub(
        "open_webui.utils.redis",
        build_sentinel_kwargs=lambda *a, **kw: {},
        build_sentinel_url=lambda *a, **kw: "",
        get_redis_client=lambda *a, **kw: None,
        get_redis_connection=lambda *a, **kw: None,
        get_sentinels_from_env=lambda *a, **kw: [],
    )

    try:
        import open_webui.models.chat_messages as cm_mod
    except Exception:
        class _DummyCol:
            def in_(self, _vals: Any) -> bool:
                return True

            def is_(self, _val: Any) -> bool:
                return True

            def __eq__(self, _other: Any) -> bool:  # type: ignore[override]
                return True

        class _DummyChatMessage:
            chat_id = _DummyCol()
            output = _DummyCol()
            role = _DummyCol()
            done = _DummyCol()

        class _DummyQuery:
            def where(self, *_a: Any, **_kw: Any) -> _DummyQuery:
                return self

        # Extrait et compile la méthode réelle get_chat_ids_with_pending_approval depuis chat_messages.py
        cm_src = (BACKEND_DIR / "open_webui" / "models" / "chat_messages.py").read_text(encoding="utf-8")
        match = re.search(
            r"(    async def get_chat_ids_with_pending_approval\(.*?\n)(?=\n    async def |\nclass |\Z)",
            cm_src,
            flags=re.DOTALL,
        )
        assert match is not None, "get_chat_ids_with_pending_approval introuvable dans chat_messages.py"
        ns: dict[str, Any] = {
            "get_async_db_context": _empty_async_db_context,
            "select": lambda *_a, **_kw: _DummyQuery(),
            "ChatMessage": _DummyChatMessage,
            "has_pending_tool_approval": lambda _out: False,
            "AsyncSession": Any,
        }
        exec("class _ExtractedChatMessages:\n" + match.group(1), ns)
        cm_mod = _stub("open_webui.models.chat_messages", ChatMessages=ns["_ExtractedChatMessages"]())

    sm_path = BACKEND_DIR / "open_webui" / "socket" / "main.py"
    spec = importlib.util.spec_from_file_location("open_webui.socket.main", sm_path)
    assert spec is not None and spec.loader is not None
    sm_mod = importlib.util.module_from_spec(spec)
    sys.modules["open_webui.socket.main"] = sm_mod
    spec.loader.exec_module(sm_mod)
    return sm_mod, cm_mod


def setUpModule() -> None:
    global _TMP_DATA_DIR, _ENV_SNAPSHOT, _SYS_PATH_SNAPSHOT, _SYS_MODULES_SNAPSHOT
    global socket_main, chat_messages_mod

    _ISOLATION_GUARD.snapshot()
    _ENV_SNAPSHOT = dict(os.environ)
    _SYS_PATH_SNAPSHOT = list(sys.path)
    _SYS_MODULES_SNAPSHOT = dict(sys.modules)

    _TMP_DATA_DIR = tempfile.mkdtemp(prefix="echo_sock_persist_")
    os.environ["DATA_DIR"] = _TMP_DATA_DIR
    os.environ.setdefault("WEBUI_SECRET_KEY", "echo-socket-test-secret")
    os.environ["WEBSOCKET_MANAGER"] = ""

    # Nettoie d'éventuels stubs open_webui injectés par des tests précédents
    for mod_name in [
        k for k, m in list(sys.modules.items())
        if (k == "open_webui" or k.startswith("open_webui.")) and getattr(m, "__file__", None) is None
    ]:
        sys.modules.pop(mod_name, None)

    for path_entry in (str(BACKEND_DIR), str(LIBS_DIR)):
        if path_entry not in sys.path:
            sys.path.insert(0, path_entry)

    try:
        import open_webui.models.chat_messages as cm_real
        import open_webui.socket.main as sm_real

        try:
            from open_webui.internal.db import engine as sync_engine

            cm_real.ChatMessage.__table__.create(bind=sync_engine, checkfirst=True)
        except Exception:
            pass

        socket_main = sm_real
        chat_messages_mod = cm_real
    except Exception:
        for mod_name in [k for k in list(sys.modules) if k == "open_webui" or k.startswith("open_webui.")]:
            sys.modules.pop(mod_name, None)
        socket_main, chat_messages_mod = _install_fallback_stubs_and_load()


def tearDownModule() -> None:
    global _TMP_DATA_DIR

    for k in list(sys.modules):
        if k not in _SYS_MODULES_SNAPSHOT:
            sys.modules.pop(k, None)
    sys.modules.update(_SYS_MODULES_SNAPSHOT)

    sys.path[:] = _SYS_PATH_SNAPSHOT

    os.environ.clear()
    os.environ.update(_ENV_SNAPSHOT)

    if _TMP_DATA_DIR and os.path.isdir(_TMP_DATA_DIR):
        shutil.rmtree(_TMP_DATA_DIR, ignore_errors=True)
        _TMP_DATA_DIR = None
    _ISOLATION_GUARD.restore()


class TestSocketInteractionsPersistence(unittest.IsolatedAsyncioTestCase):
    """Suite des 8 tests de non-régression pour la persistance des interactions Socket.IO."""

    async def asyncSetUp(self) -> None:
        self.fake_sio = _FakeSioServer()
        self._patches = [
            mock.patch.object(socket_main, "sio", self.fake_sio),
            mock.patch.object(socket_main, "WEBSOCKET_MANAGER", ""),
            mock.patch.object(socket_main, "REDIS", None),
            mock.patch.object(socket_main, "has_active_tasks", mock.AsyncMock(return_value=False)),
        ]
        # Vérifie si get_async_db_context fonctionne en environnement local ; sinon injecte un contexte vide
        if hasattr(chat_messages_mod, "get_async_db_context"):
            try:
                async with chat_messages_mod.get_async_db_context(None) as db:
                    await db.execute(chat_messages_mod.select(chat_messages_mod.ChatMessage.chat_id).limit(1))
            except Exception:
                self._patches.append(
                    mock.patch.object(chat_messages_mod, "get_async_db_context", _empty_async_db_context)
                )

        for p in self._patches:
            p.start()

        self._saved_pool = dict(socket_main.SESSION_POOL)
        socket_main.SESSION_POOL.clear()
        socket_main._CHAT_VIEW_EPOCHS.clear()
        socket_main._CHAT_ROOM_EVENTS.clear()
        socket_main._PENDING_SOCKET_INTERACTIONS.clear()

    async def asyncTearDown(self) -> None:
        socket_main._CHAT_VIEW_EPOCHS.clear()
        socket_main._CHAT_ROOM_EVENTS.clear()
        socket_main._PENDING_SOCKET_INTERACTIONS.clear()
        socket_main.SESSION_POOL.clear()
        socket_main.SESSION_POOL.update(self._saved_pool)
        for p in reversed(self._patches):
            p.stop()

    def _set_session(self, sid: str, user_id: str, chat_ids: list[str]) -> None:
        socket_main.SESSION_POOL[sid] = {
            "id": user_id,
            "chat_ids": list(chat_ids),
            "last_seen_at": time.time(),
        }

    async def test_01_ssot_constants_and_echo_events_facade(self) -> None:
        """1. Constantes SSOT & EchoEvents.confirm / EchoEvents.input."""
        self.assertEqual(echo_constants.ECHO_INTERACTION_DEFAULT_TIMEOUT_SEC, 300)
        self.assertEqual(echo_constants.ECHO_INTERACTION_MIN_TIMEOUT_SEC, 10)
        self.assertEqual(echo_constants.ECHO_INTERACTION_MAX_TIMEOUT_SEC, 600)

        captured: list[dict[str, Any]] = []
        next_reply: Any = True

        async def _caller(event: dict[str, Any]) -> Any:
            captured.append(copy.deepcopy(event))
            return next_reply

        ev = EchoEvents(caller=_caller, user_id="u1", chat_id="chat-1", message_id="m1", session_id="s1")

        # Défaut 300_000 ms sur confirm
        res = await ev.confirm("Confirmation", "Continuer ?")
        self.assertIs(res, True)
        self.assertEqual(captured[-1]["type"], "confirmation")
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 300_000)

        # Clamping min [10_000] et max [600_000] et <= 0 -> défaut 300_000
        await ev.confirm("Min", "Test", timeout_seconds=2)
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 10_000)

        await ev.confirm("Max", "Test", timeout_seconds=1800)
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 600_000)

        await ev.confirm("Zero", "Test", timeout_seconds=0)
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 300_000)

        await ev.confirm("Neg", "Test", timeout_seconds=-15)
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 300_000)

        # EchoEvents.input : défaut, clamping et retour typé
        next_reply = "valeur-saisie"
        inp_res = await ev.input("Saisie", "Entrez le jeton", placeholder="tok_...", type="password")
        self.assertEqual(inp_res, "valeur-saisie")
        self.assertEqual(captured[-1]["type"], "input")
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 300_000)
        self.assertEqual(captured[-1]["data"]["placeholder"], "tok_...")
        self.assertEqual(captured[-1]["data"]["type"], "password")

        await ev.input("SaisieMin", "Msg", timeout_seconds=1)
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 10_000)

        await ev.input("SaisieMax", "Msg", timeout_seconds=999)
        self.assertEqual(captured[-1]["data"]["timeout_ms"], 600_000)

        # Retour False / None sur dict {"error": ...}
        next_reply = {"error": "Event call timed out."}
        self.assertIs(await ev.confirm("Err", "Msg"), False)
        self.assertIsNone(await ev.input("Err", "Msg"))

    async def test_02_switch_before_emission_waits_for_chat_join(self) -> None:
        """2. Switch avant émission (Chat A lancé pendant que l'utilisateur consulte Chat B)."""
        uid, sid = "user-2", "sid-2"
        self._set_session(sid, uid, ["chat-b"])

        caller = await socket_main.get_event_call(
            {"user_id": uid, "session_id": sid, "chat_id": "chat-a", "message_id": "msg-2"}
        )
        task = asyncio.create_task(
            caller({"type": "confirmation", "data": {"title": "Confirmer", "message": "Action A"}})
        )

        await asyncio.sleep(0.05)
        self.assertFalse(task.done())
        self.assertTrue(self.fake_sio._interaction_queue.empty())
        self.assertEqual(socket_main._PENDING_SOCKET_INTERACTIONS.get("chat-a"), 1)

        user_active_events = [
            e for e in self.fake_sio.emitted
            if e["room"] == f"user:{uid}" and e["payload"]["data"]["type"] == "chat:active"
        ]
        self.assertEqual(len(user_active_events), 1)
        self.assertEqual(
            user_active_events[0]["payload"]["data"]["data"],
            {"active": True, "pending_approval": True},
        )

        # Retour de l'utilisateur sur chat-a
        self._set_session(sid, uid, ["chat-a"])
        socket_main._notify_chat_view_transition(sid, uid, "chat-a")

        call_rec = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
        self.assertEqual(call_rec["to"], sid)
        self.assertEqual(call_rec["payload"]["chat_id"], "chat-a")
        self.assertTrue(call_rec["payload"]["data"]["data"].get("interaction_id"))

        self.fake_sio.trigger_ack(sid, call_rec["ack_id"], True)
        result = await asyncio.wait_for(task, timeout=0.5)
        self.assertIs(result, True)
        self.assertEqual(socket_main._PENDING_SOCKET_INTERACTIONS.get("chat-a", 0), 0)

    async def test_03_switch_during_display_and_monotonic_remaining_ms(self) -> None:
        """3. Switch pendant affichage + retour avec décompte monotone (remaining_ms)."""
        uid, sid = "user-3", "sid-3"
        self._set_session(sid, uid, ["chat-a"])

        caller = await socket_main.get_event_call(
            {"user_id": uid, "session_id": sid, "chat_id": "chat-a", "message_id": "msg-3"}
        )
        task = asyncio.create_task(
            caller({"type": "confirmation", "data": {"title": "Action", "message": "Valider ?", "timeout_ms": 60_000}})
        )

        first_call = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
        first_iid = first_call["payload"]["data"]["data"]["interaction_id"]
        first_timeout_ms = first_call["payload"]["data"]["data"]["timeout_ms"]
        self.assertEqual([k for k in self.fake_sio.manager.callbacks[sid] if k != 0], [first_call["ack_id"]])

        # Départ vers chat-b : annulation propre, purge ACK (clé 0 conservée) et request:interaction:done
        await asyncio.sleep(0.05)
        self._set_session(sid, uid, ["chat-b"])
        socket_main._notify_chat_view_transition(sid, uid, "chat-a")

        await asyncio.sleep(0.05)
        self.assertFalse(task.done())
        self.assertIn(0, self.fake_sio.manager.callbacks[sid])
        self.assertEqual([k for k in self.fake_sio.manager.callbacks[sid] if k != 0], [])

        done_events = [
            e for e in self.fake_sio.emitted
            if e["to"] == sid and e["payload"]["data"]["type"] == "request:interaction:done"
        ]
        self.assertEqual(len(done_events), 1)
        self.assertEqual(done_events[0]["payload"]["data"]["data"]["interaction_id"], first_iid)

        # Délai supplémentaire pour vérifier la décroissance stricte du décompte monotone
        await asyncio.sleep(0.08)
        self._set_session(sid, uid, ["chat-a"])
        socket_main._notify_chat_view_transition(sid, uid, "chat-a")

        second_call = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
        second_iid = second_call["payload"]["data"]["data"]["interaction_id"]
        second_timeout_ms = second_call["payload"]["data"]["data"]["timeout_ms"]

        self.assertEqual(second_iid, first_iid)
        self.assertLess(second_timeout_ms, first_timeout_ms)

        self.fake_sio.trigger_ack(sid, second_call["ack_id"], True)
        self.assertIs(await asyncio.wait_for(task, timeout=0.5), True)

    async def test_04_subsecond_flash_roundtrip_reemits_via_view_epoch(self) -> None:
        """4. Aller-retour éclair sub-seconde (leave suivi immédiatement de join en < 10 ms)."""
        uid, sid = "user-4", "sid-4"
        self._set_session(sid, uid, ["chat-a"])

        caller = await socket_main.get_event_call(
            {"user_id": uid, "session_id": sid, "chat_id": "chat-a", "message_id": "msg-4"}
        )
        task = asyncio.create_task(
            caller({"type": "input", "data": {"title": "Entrée", "message": "Nom ?"}})
        )

        first_call = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
        t0 = time.monotonic()

        # Leave + Join immédiats dans le même tick synchrone (< 1 ms)
        self._set_session(sid, uid, [])
        socket_main._notify_chat_view_transition(sid, uid, "chat-a")
        self._set_session(sid, uid, ["chat-a"])
        socket_main._notify_chat_view_transition(sid, uid, "chat-a")

        second_call = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.35)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.35)
        self.assertNotEqual(second_call["ack_id"], first_call["ack_id"])
        self.assertEqual(
            second_call["payload"]["data"]["data"]["interaction_id"],
            first_call["payload"]["data"]["data"]["interaction_id"],
        )

        self.fake_sio.trigger_ack(sid, second_call["ack_id"], "echo-ok")
        self.assertEqual(await asyncio.wait_for(task, timeout=0.5), "echo-ok")

    async def test_05_concurrent_parallel_confirmations_gather(self) -> None:
        """5. Concurrence multi-confirmations parallèles (asyncio.gather)."""
        uid, sid, cid = "user-5", "sid-5", "chat-parallel"
        self._set_session(sid, uid, [cid])

        caller_a = await socket_main.get_event_call(
            {"user_id": uid, "session_id": sid, "chat_id": cid, "message_id": "msg-5"}
        )
        caller_b = await socket_main.get_event_call(
            {"user_id": uid, "session_id": sid, "chat_id": cid, "message_id": "msg-5"}
        )

        async def _drive_acks() -> None:
            c1 = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
            c2 = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
            by_title = {c["payload"]["data"]["data"]["title"]: c for c in (c1, c2)}
            self.assertNotEqual(
                by_title["C1"]["payload"]["data"]["data"]["interaction_id"],
                by_title["C2"]["payload"]["data"]["data"]["interaction_id"],
            )
            self.assertEqual(socket_main._PENDING_SOCKET_INTERACTIONS.get(cid), 2)

            # Résolution de C1 -> True : pending_approval doit rester True tant que C2 est actif
            before_idx = len(self.fake_sio.emitted)
            self.fake_sio.trigger_ack(sid, by_title["C1"]["ack_id"], True)
            await asyncio.sleep(0.04)
            self.assertEqual(socket_main._PENDING_SOCKET_INTERACTIONS.get(cid), 1)
            mid_active = [
                e["payload"]["data"]["data"]
                for e in self.fake_sio.emitted[before_idx:]
                if e["room"] == f"user:{uid}" and e["payload"]["data"]["type"] == "chat:active"
            ]
            self.assertTrue(mid_active and mid_active[-1]["pending_approval"] is True)

            # Résolution de C2 -> False : relâchement final de pending_approval=False
            before_idx_2 = len(self.fake_sio.emitted)
            self.fake_sio.trigger_ack(sid, by_title["C2"]["ack_id"], False)
            await asyncio.sleep(0.04)
            end_active = [
                e["payload"]["data"]["data"]
                for e in self.fake_sio.emitted[before_idx_2:]
                if e["room"] == f"user:{uid}" and e["payload"]["data"]["type"] == "chat:active"
            ]
            self.assertTrue(end_active and end_active[-1]["pending_approval"] is False)

        driver = asyncio.create_task(_drive_acks())
        res_a, res_b = await asyncio.wait_for(
            asyncio.gather(
                caller_a({"type": "confirmation", "data": {"title": "C1", "message": "M1"}}),
                caller_b({"type": "confirmation", "data": {"title": "C2", "message": "M2"}}),
            ),
            timeout=1.5,
        )
        await driver

        self.assertIs(res_a, True)
        self.assertIs(res_b, False)
        self.assertEqual(socket_main._PENDING_SOCKET_INTERACTIONS.get(cid, 0), 0)

    async def test_06_chat_messages_pending_approval_ssot_union(self) -> None:
        """6. Union SSOT ChatMessages.get_chat_ids_with_pending_approval."""
        uid, sid = "user-6", "sid-6"
        self._set_session(sid, uid, ["chat-a"])

        initial = await chat_messages_mod.ChatMessages.get_chat_ids_with_pending_approval(["chat-a", "chat-other"])
        self.assertEqual(initial, set())

        caller = await socket_main.get_event_call(
            {"user_id": uid, "session_id": sid, "chat_id": "chat-a", "message_id": "msg-6"}
        )
        task = asyncio.create_task(
            caller({"type": "confirmation", "data": {"title": "Union", "message": "Check"}})
        )

        call_rec = await asyncio.wait_for(self.fake_sio.next_interaction_call(), timeout=0.5)
        during = await chat_messages_mod.ChatMessages.get_chat_ids_with_pending_approval(["chat-a", "chat-other"])
        self.assertEqual(during, {"chat-a"})

        self.fake_sio.trigger_ack(sid, call_rec["ack_id"], True)
        await asyncio.wait_for(task, timeout=0.5)

        after = await chat_messages_mod.ChatMessages.get_chat_ids_with_pending_approval(["chat-a", "chat-other"])
        self.assertEqual(after, set())

    async def test_07_ssot_timeout_expiration_cleanup(self) -> None:
        """7. Expiration de timeout SSOT, purge callbacks, _PENDING_SOCKET_INTERACTIONS et interaction:done."""
        uid, sid, cid = "user-7", "sid-7", "chat-timeout"
        self._set_session(sid, uid, [cid])

        with mock.patch.object(socket_main, "WEBSOCKET_EVENT_CALLER_TIMEOUT", 0.08):
            caller = await socket_main.get_event_call(
                {"user_id": uid, "session_id": sid, "chat_id": cid, "message_id": "msg-7"}
            )
            res = await asyncio.wait_for(
                caller({"type": "confirmation", "data": {"title": "Timeout", "message": "Wait"}}),
                timeout=1.0,
            )

        self.assertEqual(res, {"error": "Event call timed out. The browser tab may be inactive or closed."})
        self.assertEqual(socket_main._PENDING_SOCKET_INTERACTIONS.get(cid, 0), 0)
        self.assertIn(0, self.fake_sio.manager.callbacks[sid])
        self.assertEqual([k for k in self.fake_sio.manager.callbacks[sid] if k != 0], [])

        done_events = [
            e for e in self.fake_sio.emitted
            if e["to"] == sid and e["payload"]["data"]["type"] == "request:interaction:done"
        ]
        self.assertEqual(len(done_events), 1)

    async def test_08_frontend_static_contracts(self) -> None:
        """8. Contrats statiques Frontend (ConfirmDialog.svelte & Chat.svelte)."""
        confirm_src = (FRONTEND_DIR / "common" / "ConfirmDialog.svelte").read_text(encoding="utf-8")
        self.assertIn("export let scopedToContainer = false;", confirm_src)
        self.assertIn("export let closeOnOutsideClick = true;", confirm_src)
        self.assertIn("if (closeOnOutsideClick) cancelHandler();", confirm_src)
        self.assertIsNone(
            re.search(r"on:mousedown=\{\(\)\s*=>\s*\{\s*cancelHandler\(\);\s*\}\}", confirm_src)
        )
        self.assertIn("modal absolute inset-0", confirm_src)

        chat_src = (FRONTEND_DIR / "chat" / "Chat.svelte").read_text(encoding="utf-8")
        self.assertIn("const clearLocalBrowserInteractions = () =>", chat_src)
        self.assertIn("const getCancelledInteractionValue = (interaction: BrowserInteraction)", chat_src)

        nav_match = re.search(r"const navigateHandler = async \(\) => \{.*?\n\t\};", chat_src, flags=re.DOTALL)
        self.assertIsNotNone(nav_match)
        assert nav_match is not None
        self.assertIn("clearLocalBrowserInteractions();", nav_match.group(0))
        self.assertNotIn("cancelBrowserInteractions();", nav_match.group(0))

        init_match = re.search(r"const initNewChat = async \(\) => \{.*?\n\t\};", chat_src, flags=re.DOTALL)
        self.assertIsNotNone(init_match)
        assert init_match is not None
        self.assertIn("clearLocalBrowserInteractions();", init_match.group(0))
        self.assertNotIn("cancelBrowserInteractions();", init_match.group(0))

        self.assertIn("$socket?.on('disconnect', clearLocalBrowserInteractions);", chat_src)
        self.assertIn("$socket?.off('disconnect', clearLocalBrowserInteractions);", chat_src)
        self.assertNotIn("$socket?.on('disconnect', cancelBrowserInteractions);", chat_src)

        mismatch_guard = re.search(r"if \(event\.chat_id !== \$chatId\) \{[^}]*\}", chat_src)
        self.assertIsNotNone(mismatch_guard)
        assert mismatch_guard is not None
        self.assertNotIn("cancelled", mismatch_guard.group(0))

        pane_start = chat_src.index("data-main-chat-pane")
        tabs_start = chat_src.index("<ChatTabs", pane_start)
        pane_slice = chat_src[pane_start:tabs_start]
        self.assertGreaterEqual(pane_slice.count("scopedToContainer={true}"), 3)
        self.assertGreaterEqual(pane_slice.count("closeOnOutsideClick={false}"), 3)


def _dict_has_running_clear_kind(node: ast.AST) -> bool:
    """Verifie qu'un noeud AST dict contient 'kind': 'running_clear'."""
    if not isinstance(node, ast.Dict):
        return False
    for key, val in zip(node.keys, node.values):
        if (
            isinstance(key, ast.Constant)
            and key.value == "kind"
            and isinstance(val, ast.Constant)
            and val.value == "running_clear"
        ):
            return True
    return False


def _subtree_emits_running_clear(nodes: list[ast.stmt]) -> bool:
    """Detecte une emission event_emitter status kind=running_clear."""
    for stmt in nodes:
        for node in ast.walk(stmt):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Name) and func.id == "event_emitter"):
                continue
            if not node.args or not isinstance(node.args[0], ast.Dict):
                continue
            outer = node.args[0]
            has_status_type = False
            data_node = None
            for k, v in zip(outer.keys, outer.values):
                if isinstance(k, ast.Constant) and k.value == "type":
                    has_status_type = (
                        isinstance(v, ast.Constant) and v.value == "status"
                    )
                elif isinstance(k, ast.Constant) and k.value == "data":
                    data_node = v
            if (
                has_status_type
                and data_node is not None
                and _dict_has_running_clear_kind(data_node)
            ):
                return True
    return False


def _is_chats_add_status_call(node: ast.AST) -> bool:
    """Detecte un appel a Chats.add_message_status_to_chat_by_id_and_..."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "add_message_status_to_chat_by_id_and_message_id"
        and isinstance(func.value, ast.Name)
        and func.value.id == "Chats"
    )


class TestEchoEventsStatusProtocol(unittest.TestCase):
    """Couvre EchoEvents (3 cles), normalisation, persistence et finally."""

    def _collect_events(self, coro_factory):
        captured = []

        async def _emitter(payload):
            captured.append(payload)

        async def _runner():
            events = echo_events.EchoEvents(emitter=_emitter)
            await coro_factory(events)

        asyncio.run(_runner())
        return captured

    def test_major_running_error_clear_running(self) -> None:
        async def _run(events):
            await events.major("Etape   majeure....")
            await events.running("Traitement   en cours......")
            await events.error("Echec   reseau....")
            await events.clear_running()

        emitted = self._collect_events(_run)
        self.assertEqual(len(emitted), 4)
        self.assertEqual(
            emitted[0],
            {
                "type": "status",
                "data": {
                    "description": "Etape majeure...",
                    "done": True,
                    "hidden": False,
                    "kind": "major",
                },
            },
        )
        self.assertEqual(
            emitted[1],
            {
                "type": "status",
                "data": {
                    "description": "Traitement en cours...",
                    "done": False,
                    "hidden": False,
                    "kind": "running",
                },
            },
        )
        self.assertEqual(
            emitted[2],
            {
                "type": "status",
                "data": {
                    "description": "Echec reseau...",
                    "done": True,
                    "hidden": False,
                    "kind": "error",
                },
            },
        )
        self.assertEqual(
            emitted[3],
            {
                "type": "status",
                "data": {
                    "description": "",
                    "done": True,
                    "hidden": False,
                    "kind": "running_clear",
                },
            },
        )

    def test_status_backward_compatibility(self) -> None:
        async def _run(events):
            await events.status("Message   legacy....")
            await events.status("Avec kind", done=True, kind="major")

        emitted = self._collect_events(_run)
        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[0]["type"], "status")
        self.assertNotIn("kind", emitted[0]["data"])
        self.assertEqual(
            emitted[0]["data"]["description"], "Message legacy..."
        )
        self.assertEqual(emitted[1]["data"].get("kind"), "major")

    def test_normalize_status_description(self) -> None:
        norm = echo_events._normalize_status_description
        self.assertEqual(norm("Test...."), "Test...")
        self.assertEqual(norm("Test......"), "Test...")
        self.assertEqual(norm("🚀  Démarrage   rapide"), "🚀 Démarrage rapide")
        self.assertEqual(norm("Déjà propre..."), "Déjà propre...")
        self.assertEqual(norm(""), "")
        self.assertEqual(norm("   "), "")

    def test_socket_main_skips_persisting_running_statuses(self) -> None:
        tree = ast.parse(SOCKET_MAIN_PATH.read_text(encoding="utf-8"))
        status_if = None
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            test = node.test
            if (
                isinstance(test, ast.Compare)
                and isinstance(test.left, ast.Name)
                and test.left.id == "event_type"
                and len(test.ops) == 1
                and isinstance(test.ops[0], ast.Eq)
                and len(test.comparators) == 1
                and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value == "status"
            ):
                status_if = node
                break

        self.assertIsNotNone(
            status_if, "Branche if event_type == 'status' absente"
        )
        assert status_if is not None

        guard_if = None
        for stmt in status_if.body:
            if isinstance(stmt, ast.If):
                guard_if = stmt
                break
        self.assertIsNotNone(
            guard_if, "Garde anti-persistance running absente"
        )
        assert guard_if is not None

        cmp_node = guard_if.test
        self.assertIsInstance(cmp_node, ast.Compare)
        assert isinstance(cmp_node, ast.Compare)
        self.assertIsInstance(cmp_node.ops[0], ast.NotIn)
        excluded_node = cmp_node.comparators[0]
        self.assertIsInstance(excluded_node, (ast.Tuple, ast.List, ast.Set))
        excluded = {
            elt.value
            for elt in excluded_node.elts
            if isinstance(elt, ast.Constant)
        }
        self.assertEqual(excluded, {"running", "running_clear"})

        has_persist_call = any(
            _is_chats_add_status_call(n)
            for stmt in guard_if.body
            for n in ast.walk(stmt)
        )
        self.assertTrue(
            has_persist_call,
            "Chats.add_message_status_to_chat_by_id_and_message_id absent",
        )

        # Verifie qu'aucun appel non garde ne subsiste en dehors du guard_if
        for stmt in status_if.body:
            if stmt is guard_if:
                continue
            self.assertFalse(
                any(_is_chats_add_status_call(n) for n in ast.walk(stmt))
            )

    def test_middleware_emits_running_clear_in_finally_blocks(self) -> None:
        tree = ast.parse(MIDDLEWARE_PATH.read_text(encoding="utf-8"))

        resume_fn = next(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "resume_tool_calls"
            ),
            None,
        )
        self.assertIsNotNone(resume_fn, "resume_tool_calls introuvable")
        assert resume_fn is not None
        resume_has_finally_clear = any(
            isinstance(n, ast.Try)
            and _subtree_emits_running_clear(n.finalbody)
            for n in ast.walk(resume_fn)
        )
        self.assertTrue(
            resume_has_finally_clear,
            "finally running_clear absent dans resume_tool_calls",
        )

        gather_has_finally_clear = False
        for n in ast.walk(tree):
            if not isinstance(n, ast.Try):
                continue
            calls_gather = any(
                isinstance(c, ast.Call)
                and isinstance(c.func, ast.Attribute)
                and c.func.attr == "gather"
                and isinstance(c.func.value, ast.Name)
                and c.func.value.id == "asyncio"
                for stmt in n.body
                for c in ast.walk(stmt)
            )
            if calls_gather and _subtree_emits_running_clear(n.finalbody):
                gather_has_finally_clear = True
                break
        self.assertTrue(
            gather_has_finally_clear,
            "finally running_clear absent autour de asyncio.gather",
        )


class TestSubagentAndRagMajorStatus(unittest.TestCase):
    """Couvre thinking_level_override, jalon major sous-agent N1 et 4 mutations memoire/RAG."""

    @classmethod
    def setUpClass(cls) -> None:
        tools_dir = str(REPO_ROOT / "12-owui-tools")
        cls._added_tools_dir = False
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
            cls._added_tools_dir = True
        import echo_core
        import echo_subagent_hub
        import echo_state_manager
        import echo_i18n
        import engines
        from engines import helpers as engine_helpers
        from engines import specs as engine_specs
        import memory_and_rag_tool

        cls.echo_core = echo_core
        cls.hub = echo_subagent_hub
        cls.state_mod = echo_state_manager
        cls.echo_i18n = echo_i18n
        cls.engines = engines
        cls.engine_helpers = engine_helpers
        cls.engine_specs = engine_specs
        cls.rag_tool_mod = memory_and_rag_tool

    @classmethod
    def tearDownClass(cls) -> None:
        tools_dir = str(REPO_ROOT / "12-owui-tools")
        if cls._added_tools_dir and tools_dir in sys.path:
            sys.path.remove(tools_dir)

    def _make_fake_router(self, default_level: str = "low") -> Any:
        thinking = self.engine_specs.ThinkingSpec(
            mode="levels",
            mapping={"low": "LOW", "medium": "MEDIUM", "high": "HIGH"},
            default_level=default_level,
        )
        eng = SimpleNamespace(
            spec=SimpleNamespace(
                engine_id="custom-openai",
                short_name="TestEng",
                model_selection_mode="dynamic",
                service_tiers=None,
            )
        )
        m_spec = SimpleNamespace(id="model-test", thinking=thinking)

        class _FakeRouter:
            def resolve_binding(self, user_id, base_key, **kwargs):
                return eng, m_spec, {"thinking_level": default_level}

        return _FakeRouter

    def _make_qdrant_client(self, *, count: int = 2) -> Any:
        class _Resp:
            def __init__(self, status_code: int, data: dict[str, Any]) -> None:
                self.status_code = status_code
                self._data = data
                self.text = str(data)

            def json(self) -> dict[str, Any]:
                return self._data

        class _Client:
            async def get(self, url: str, **kwargs: Any) -> _Resp:
                return _Resp(404, {})

            async def put(self, url: str, **kwargs: Any) -> _Resp:
                return _Resp(200, {"status": "ok"})

            async def post(self, url: str, **kwargs: Any) -> _Resp:
                if url.endswith("/points/count"):
                    return _Resp(200, {"result": {"count": count}})
                if url.endswith("/points/delete"):
                    return _Resp(200, {"status": "ok"})
                if url.endswith("/points/scroll"):
                    return _Resp(200, {"result": {"points": [], "next_page_offset": None}})
                if url.endswith("/points/search"):
                    return _Resp(200, {"result": []})
                return _Resp(200, {"result": []})

        return _Client()

    def test_format_model_status_display_thinking_level_override(self) -> None:
        fake_router = self._make_fake_router(default_level="low")()
        base_disp = self.engine_helpers.format_model_status_display(
            fake_router, "u1", "MODEL_APOLLO", lang="fr"
        )
        override_disp = self.engine_helpers.format_model_status_display(
            fake_router,
            "u1",
            "MODEL_APOLLO",
            lang="fr",
            thinking_level_override="high",
        )
        self.assertIn(" - low", base_disp)
        self.assertIn(" - high", override_disp)
        self.assertIn("TestEng - model-test - high", override_disp)

    def _run_subagent_until_sem(
        self,
        *,
        engine: str = "delegate",
        depth: int = 1,
        parent_sid: str | None = None,
        role_name: str | None = "Chercheur",
        target_model_key: str = "MODEL_APOLLO:high",
        suppress_invoke_major: bool = False,
    ) -> list[dict[str, Any]]:
        captured: list[dict[str, Any]] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            captured.append(payload)

        class _StopAfterInvoke(Exception):
            pass

        class _FakeState:
            def __init__(self, user_id: str, chat_id: str) -> None:
                self.user_id = user_id
                self.chat_id = chat_id

        fake_router_cls = self._make_fake_router(default_level="low")

        async def _run() -> None:
            with (
                mock.patch.object(self.state_mod, "EchoStateManager", _FakeState),
                mock.patch.object(self.hub, "get_subagent_meta", return_value={}),
                mock.patch.object(self.hub, "get_subagent_system_prompt", return_value="sys"),
                mock.patch.object(self.hub, "save_subagent_system_prompt"),
                mock.patch.object(self.echo_core, "clamp_model", side_effect=lambda m, *_: m),
                mock.patch.object(self.engines, "EchoEngineRouter", fake_router_cls),
                mock.patch.object(
                    self.hub,
                    "get_chat_subagent_semaphore",
                    side_effect=_StopAfterInvoke,
                ),
            ):
                try:
                    await self.hub.EchoSubagentController.run_or_resume(
                        user_id="u1",
                        chat_id="c1",
                        task="Analyser",
                        sub_sid="dlg_test1",
                        target_model_key=target_model_key,
                        engine=engine,
                        role_name=role_name,
                        parent_sid=parent_sid,
                        depth=depth,
                        suppress_invoke_major=suppress_invoke_major,
                        __event_emitter__=_emitter,
                        lang="fr",
                    )
                except _StopAfterInvoke:
                    pass

        asyncio.run(_run())
        return captured

    def test_subagent_invoke_emits_major_only_at_depth_one(self) -> None:
        ev_with_role = self._run_subagent_until_sem(role_name="Chercheur")
        majors = [e for e in ev_with_role if e.get("type") == "status" and e["data"].get("kind") == "major"]
        self.assertEqual(len(majors), 1)
        data = majors[0]["data"]
        self.assertTrue(data["done"])
        self.assertNotIn("...", data["description"])
        self.assertIn("dlg_test1", data["description"])
        self.assertIn("Chercheur", data["description"])
        self.assertIn("high", data["description"])

        ev_no_role = self._run_subagent_until_sem(role_name=None)
        majors_no_role = [e for e in ev_no_role if e.get("type") == "status" and e["data"].get("kind") == "major"]
        self.assertEqual(len(majors_no_role), 1)
        self.assertIn("dlg_test1", majors_no_role[0]["data"]["description"])
        self.assertNotIn("...", majors_no_role[0]["data"]["description"])

        for kwargs in (
            {"depth": 2},
            {"engine": "council"},
            {"suppress_invoke_major": True},
        ):
            ev = self._run_subagent_until_sem(**kwargs)
            self.assertEqual(
                [e for e in ev if e.get("type") == "status" and e["data"].get("kind") == "major"],
                [],
                f"Jalon major inattendu pour {kwargs}",
            )

    def _run_rag_call(self, coro_factory, *, as_subagent: bool) -> list[dict[str, Any]]:
        captured: list[dict[str, Any]] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            captured.append(payload)

        async def _run() -> None:
            token = None
            if as_subagent:
                token = echo_constants.ECHO_SUBAGENT_CONTEXT.set(
                    {"is_subagent": True, "sub_sid": "dlg_sub1"}
                )
            try:
                fake_client = self._make_qdrant_client(count=3)
                with (
                    mock.patch.object(self.rag_tool_mod, "get_internal_http_client", return_value=fake_client),
                    mock.patch.object(
                        self.rag_tool_mod.echo_rag,
                        "ensure_meta_artifacts_collection",
                        new=mock.AsyncMock(return_value=(True, None)),
                    ),
                    mock.patch.object(
                        self.rag_tool_mod.echo_rag,
                        "generate_embedding",
                        new=mock.AsyncMock(return_value=[0.1, 0.2]),
                    ),
                    mock.patch.object(
                        self.rag_tool_mod.echo_rag,
                        "index_text_in_ephemeral_rag",
                        new=mock.AsyncMock(return_value=(4, None)),
                    ),
                    mock.patch.object(
                        self.rag_tool_mod.EchoCompactionEngine,
                        "load_active_branch_ids",
                        new=mock.AsyncMock(return_value=[]),
                    ),
                ):
                    await coro_factory(_emitter)
            finally:
                if token is not None:
                    echo_constants.ECHO_SUBAGENT_CONTEXT.reset(token)

        asyncio.run(_run())
        return captured

    def test_memory_and_rag_mutations_emit_major_and_reads_do_not(self) -> None:
        tools = self.rag_tool_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1", "variables": {"lang": "fr"}}

        for as_subagent in (False, True):
            ev_upd = self._run_rag_call(
                lambda em: tools.update_meta_artifact(
                    artifact_name="alignment_profile",
                    memory_id="pref_concise",
                    fact="Réponses concises.",
                    importance="4",
                    tags=None,
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            upd_maj = [e for e in ev_upd if e["data"].get("kind") == "major"]
            self.assertEqual(len(upd_maj), 1)
            self.assertTrue(upd_maj[0]["data"]["done"])
            self.assertNotIn("...", upd_maj[0]["data"]["description"])

            ev_del_mem = self._run_rag_call(
                lambda em: tools.delete_meta_artifact_item(
                    memory_id="pref_concise",
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            del_mem_maj = [e for e in ev_del_mem if e["data"].get("kind") == "major"]
            self.assertEqual(len(del_mem_maj), 1)
            self.assertTrue(del_mem_maj[0]["data"]["done"])
            self.assertNotIn("...", del_mem_maj[0]["data"]["description"])

            ev_del_src = self._run_rag_call(
                lambda em: tools.delete_session_context_source(
                    source_id="src_demo",
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            del_src_maj = [e for e in ev_del_src if e["data"].get("kind") == "major"]
            self.assertEqual(len(del_src_maj), 1)
            self.assertTrue(del_src_maj[0]["data"]["done"])
            self.assertNotIn("...", del_src_maj[0]["data"]["description"])

            ev_save_src = self._run_rag_call(
                lambda em: tools.save_session_context(
                    text="Contenu de test",
                    source_id="src_demo",
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            save_maj = [e for e in ev_save_src if e["data"].get("kind") == "major"]
            self.assertEqual(len(save_maj), 1)
            self.assertTrue(save_maj[0]["data"]["done"])
            self.assertNotIn("...", save_maj[0]["data"]["description"])
            eff_lang = tools._resolve_lang(user["id"], meta)
            expected_indexed = self.echo_i18n.t(
                "echo.tool.memory.source_indexed", eff_lang, source_id="src_demo", count=4
            )
            expected_deleted = self.echo_i18n.t(
                "echo.tool.memory.source_deleted", eff_lang, source_id="src_demo", count=3
            )
            self.assertEqual(save_maj[0]["data"]["description"], expected_indexed)
            self.assertNotEqual(save_maj[0]["data"]["description"], expected_deleted)

        ev_search_meta = self._run_rag_call(
            lambda em: tools.search_meta_artifacts(
                query="concise",
                artifact_name=None,
                __user__=user,
                __metadata__=meta,
                __event_emitter__=em,
            ),
            as_subagent=False,
        )
        self.assertEqual([e for e in ev_search_meta if e["data"].get("kind") == "major"], [])
        self.assertEqual(
            [e["data"].get("kind") for e in ev_search_meta],
            ["running", "running_clear"],
        )

        ev_search_meta_global = self._run_rag_call(
            lambda em: tools.search_meta_artifacts(
                query=None,
                artifact_name=None,
                __user__=user,
                __metadata__=meta,
                __event_emitter__=em,
            ),
            as_subagent=False,
        )
        self.assertEqual([e for e in ev_search_meta_global if e["data"].get("kind") == "major"], [])
        self.assertEqual(
            [e["data"].get("kind") for e in ev_search_meta_global],
            ["running", "running_clear"],
        )

        ev_search_rag = self._run_rag_call(
            lambda em: tools.search_sessions_context(
                mode="inventory",
                __user__=user,
                __metadata__=meta,
                __event_emitter__=em,
            ),
            as_subagent=False,
        )
        self.assertEqual([e for e in ev_search_rag if e["data"].get("kind") == "major"], [])
        self.assertTrue(any(e["data"].get("kind") == "running" for e in ev_search_rag))


if __name__ == "__main__":
    unittest.main()
