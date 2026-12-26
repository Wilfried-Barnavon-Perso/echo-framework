import asyncio
import weakref
from uuid import UUID

TEMPORARY_CHAT_ID_PREFIX = 'temporary:'
LEGACY_TEMPORARY_CHAT_ID_PREFIX = 'local:'  # Legacy temporary chat prefix.
CHANNEL_CHAT_ID_PREFIX = 'channel:'

TEMPORARY_CHAT_ID_PREFIXES = (
    TEMPORARY_CHAT_ID_PREFIX,
    LEGACY_TEMPORARY_CHAT_ID_PREFIX,
)
NON_SAVED_CHAT_ID_PREFIXES = (*TEMPORARY_CHAT_ID_PREFIXES, CHANNEL_CHAT_ID_PREFIX)

_CHAT_TURN_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def get_chat_turn_lock(chat_id: str) -> asyncio.Lock:
    """Return a per-chat asyncio.Lock held only while strong references exist."""
    lock = _CHAT_TURN_LOCKS.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _CHAT_TURN_LOCKS[chat_id] = lock
    return lock


def is_saved_chat_id(chat_id: str | None) -> bool:
    return bool(chat_id) and not chat_id.startswith(NON_SAVED_CHAT_ID_PREFIXES)


def is_temporary_chat_id(chat_id: str | None) -> bool:
    return bool(chat_id) and chat_id.startswith(TEMPORARY_CHAT_ID_PREFIXES)


def get_temporary_chat_session_id(chat_id: str) -> str | None:
    for prefix in TEMPORARY_CHAT_ID_PREFIXES:
        if chat_id.startswith(prefix):
            value = chat_id.removeprefix(prefix)
            session_id, separator, conversation_id = value.partition(':')
            if not session_id:
                return None
            if separator:
                try:
                    if str(UUID(conversation_id)) != conversation_id:
                        return None
                except ValueError:
                    return None
            return session_id
    return None
