# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Turn Engine (V7 Clean Room)
author: ECHO Team
version: 7.0.0.2
license: Apache-2.0
description: Moteur souverain de cycle de tour ECHO V7 (EchoTurnRegistry, pipeline Inlet/Outlet, Pipe.pipe, outils Semaphore(5), Approval Gate, Fast-Track, EchoSystemEventBus, SSE OpenAI).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-08 — Sortie de _trigger_post_turn_drain hors verrou get_chat_turn_lock (anti-deadlock post-tour, garde if not paused_for_approval).
# 7.0.0.1: Lot V7-07 (SD2.2) — Création Clean Room Apache-2.0 du moteur de tour unifié ECHO V7.

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Sequence
import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import inspect
import json
import logging
import re
import threading
import time
from typing import Any, Literal, Optional
import uuid
import weakref

from pydantic import BaseModel

try:
    from fastapi.responses import StreamingResponse
except ImportError:  # pragma: no cover - mode headless sans FastAPI
    StreamingResponse = None  # type: ignore[assignment,misc]

try:
    from echo_constants import ECHO_MAX_PARALLEL_TOOLS_PER_TURN, is_automation_context
except ImportError:  # pragma: no cover - fallback minimal isolé
    ECHO_MAX_PARALLEL_TOOLS_PER_TURN = 5

    def is_automation_context(metadata: Any = None) -> bool:
        return False

from echo_eval_bridge import format_openai_chat_completion
from echo_events import EchoEvents
from echo_host_store import (
    HostChatMessages,
    HostChats,
    HostConfig,
    HostFiles,
    HostFunctions,
    HostModels,
    HostNotifications,
    HostRuntime,
    HostUsers,
    is_saved_chat_id as _host_is_saved_chat_id,
)
from echo_net_safety import validate_url
from echo_paths import EMBED_URI_PREFIX, save_embed_html_document
from echo_tool_specs import load_tools_for_turn, validate_valves
from echo_window_manager import ECHO_WM_TURN_META_SUBTYPES, get_window_manager

logger = logging.getLogger("echo.turn_engine")

# ---------------------------------------------------------------------------
# Constantes nommées SSOT (zéro valeur magique)
# ---------------------------------------------------------------------------

TURN_DELTA_FLUSH_INTERVAL_SEC: float = 0.150
TURN_DELTA_FLUSH_CHAR_THRESHOLD: int = 256
TURN_TASK_CANCEL_TIMEOUT_SEC: float = 5.0
TURN_MAX_TOOL_ITERATIONS: int = 32
TURN_MAX_TOOL_REPETITIONS: int = 2
TURN_EMBED_EXTERNALIZE_MIN_CHARS: int = 4096
TURN_DEFAULT_FILTER_PRIORITY: int = 0
TURN_ORCHESTRATOR_MODEL_ID: str = "echo_orchestrator"
TURN_FAST_TRACK_TASKS: frozenset[str] = frozenset(
    {
        "title_generation",
        "tags_generation",
        "follow_up_generation",
        "image_prompt_generation",
        "emoji_generation",
        "autocomplete_generation",
        "query_generation",
    }
)
TURN_TOOL_APPROVAL_MODES: frozenset[str] = frozenset({"full", "ask", "auto"})
TURN_TOOL_RESOLVE_ACTIONS: frozenset[str] = frozenset({"approve", "reject", "answer"})
TURN_TOOL_STATUS_PENDING: str = "pending"
TURN_TOOL_STATUS_COMPLETED: str = "completed"
TURN_TOOL_STATUS_INCOMPLETE: str = "incomplete"
TURN_TOOL_STATUS_REJECTED: str = "rejected"
TURN_TOOL_STATUS_FAILED: str = "failed"
TURN_TOOL_STATUS_REQUIRES_APPROVAL: str = "requires_approval"
TURN_FINISH_REASON_STOP: str = "stop"
TURN_FINISH_REASON_TOOL_CALLS: str = "tool_calls"
TURN_FINISH_REASON_ERROR: str = "error"
TURN_FINISH_REASON_FAILED: str = "failed"
TURN_SSE_DONE_FRAME: str = "data: [DONE]\n\n"
TURN_SSE_DATA_PREFIX: str = "data: "
TURN_SSE_FRAME_SUFFIX: str = "\n\n"
TURN_SSE_MEDIA_TYPE: str = "text/event-stream"
TURN_TEMP_CHAT_PREFIXES: tuple[str, ...] = ("temporary:", "local:")
TURN_AUTOMATION_SESSION_PREFIX: str = "automation:"
TURN_USER_ROOM_PREFIX: str = "user:"
TURN_SYSTEM_EVENT_CHAT_CLONED: str = "chat.cloned"
TURN_LEGACY_SIO_STATUS_EVENT: str = "status"
TURN_LEGACY_SIO_DELTA_EVENTS: frozenset[str] = frozenset(
    {"chat:message:delta", "chat:completion"}
)
TURN_PERSISTED_STATUS_KINDS: frozenset[str] = frozenset({"major", "error"})
TURN_STATUS_KIND_ALIASES: dict[str, str] = {"clear_running": "running_clear"}
TURN_IMAGE_DATA_URI_PREFIX: str = "data:image/"
TURN_HTTP_URL_PREFIXES: tuple[str, ...] = ("http://", "https://")
TURN_DEFAULT_EXTENSION: str = "bin"
TURN_DEFAULT_IMAGE_EXTENSION: str = "png"
TURN_DEFAULT_CONTENT_TYPE: str = "application/octet-stream"
TURN_MIN_PARALLEL_TOOLS: int = 1
TURN_AUTOMATION_BLOCKED_MSG: str = (
    "Interaction bloquée : exécution automatisée sans opérateur interactif."
)
TURN_RECOVER_FENCE_TAG: str = "tool_call"
TURN_TOOL_DEFAULT_ARGS_JSON: str = "{}"
TURN_TASK_PLACEHOLDER_TYPE: str = "{{TYPE}}"
TURN_TASK_PLACEHOLDER_PROMPT: str = "{{PROMPT}}"
TURN_TASK_PLACEHOLDER_MESSAGES: str = "{{MESSAGES}}"
TURN_EMBED_OPEN_TAG: str = "<html"
TURN_EMBED_DOCTYPE_TAG: str = "<!doctype html"
TURN_DEFAULT_DURATION_INFINITE: str = "-1"
TURN_AUTO_READONLY_PREFIXES: tuple[str, ...] = (
    "get_",
    "list_",
    "read_",
    "search_",
    "fetch_",
    "lookup_",
    "check_",
    "inspect_",
    "show_",
    "describe_",
)
TURN_MIME_TO_EXT: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/svg+xml": "svg",
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/html": "html",
    "application/json": "json",
}
TURN_DURATION_UNIT_SECONDS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}
TURN_LEGACY_SIO_META_MAP: dict[str, str] = {
    "chat:list": "list",
    "chat:message:error": "error",
    "chat:title": "title",
    "chat:tags": "tags",
    "chat:message:follow_ups": "follow_ups",
    "chat:outlet": "outlet",
    "chat:tasks:cancel": "cancel",
    "chat:messages": "messages",
    "files": "files",
    "embeds": "embeds",
    "source": "source",
    "citation": "citation",
    "code_execution": "code_execution",
    "voice": "voice",
    "reload": "reload",
}
TURN_OPENAI_PARAM_KEYS: tuple[str, ...] = (
    "temperature",
    "top_p",
    "max_tokens",
    "max_completion_tokens",
    "frequency_penalty",
    "presence_penalty",
    "stop",
    "seed",
    "response_format",
    "reasoning_effort",
)
TURN_FILTER_PHASES: frozenset[str] = frozenset({"inlet", "outlet"})
TURN_POST_TURN_SCHEDULER_MODULE: str = "echo_scheduler"
TURN_POST_TURN_SCHEDULER_FN: str = "drain_queued_automations_for_chat"
TURN_DEFAULT_FALLBACK_COMPLETION_PREFIX: str = "chatcmpl_"

TURN_DURATION_TOKEN_RE = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)
TURN_BASE64_DATA_URI_RE = re.compile(
    r"^data:(?P<mime>[a-zA-Z0-9.+/-]+);base64,(?P<data>[A-Za-z0-9+/=\s]+)$",
    re.DOTALL,
)
TURN_MARKDOWN_BASE64_IMG_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\((?P<uri>data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+)\)"
)
TURN_EMBED_HTML_RE = re.compile(r"(?is)(?:<!doctype\s+html|<html\b)")
TURN_RECOVER_TOOL_XML_RE = re.compile(
    r"<tool_call>\s*(\{.*?\})\s*</tool_call>",
    re.DOTALL | re.IGNORECASE,
)
TURN_RECOVER_TOOL_FENCE_RE = re.compile(
    r"```(?:json|tool_call)?\s*(\{[^`]*\"name\"\s*:[^`]*\})\s*```",
    re.DOTALL | re.IGNORECASE,
)
TURN_JSON_ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)
TURN_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)

# Références SSOT conservées en surface publique pour les vérificateurs / intégrateurs
TURN_REFERENCED_HOST_DAOS: tuple[str, ...] = (
    HostChats.__name__,
    HostChatMessages.__name__,
    HostFunctions.__name__,
    HostModels.__name__,
    HostUsers.__name__,
    HostConfig.__name__,
    HostFiles.__name__,
)

# ---------------------------------------------------------------------------
# Registres internes thread-safe
# ---------------------------------------------------------------------------

_CHAT_LOCK_GUARD = threading.Lock()
_CHAT_TURN_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_TURN_REGISTRY_INSTANCE: Optional["EchoTurnRegistry"] = None
_TURN_REGISTRY_LOCK = threading.Lock()
_SYSTEM_EVENT_BUS_INSTANCE: Optional["EchoSystemEventBus"] = None
_SYSTEM_EVENT_BUS_LOCK = threading.Lock()
_POST_TURN_DRAIN_HOOK: Optional[Callable[[str], Awaitable[Any]]] = None

__all__ = [
    # Constantes
    "TURN_DELTA_FLUSH_INTERVAL_SEC",
    "TURN_DELTA_FLUSH_CHAR_THRESHOLD",
    "TURN_TASK_CANCEL_TIMEOUT_SEC",
    "TURN_MAX_TOOL_ITERATIONS",
    "TURN_MAX_TOOL_REPETITIONS",
    "TURN_EMBED_EXTERNALIZE_MIN_CHARS",
    "TURN_DEFAULT_FILTER_PRIORITY",
    "TURN_ORCHESTRATOR_MODEL_ID",
    "TURN_FAST_TRACK_TASKS",
    "TURN_TOOL_APPROVAL_MODES",
    "TURN_TOOL_RESOLVE_ACTIONS",
    "TURN_TOOL_STATUS_PENDING",
    "TURN_TOOL_STATUS_COMPLETED",
    "TURN_TOOL_STATUS_INCOMPLETE",
    "TURN_TOOL_STATUS_REJECTED",
    "TURN_TOOL_STATUS_FAILED",
    "TURN_TOOL_STATUS_REQUIRES_APPROVAL",
    "TURN_FINISH_REASON_STOP",
    "TURN_FINISH_REASON_TOOL_CALLS",
    "TURN_FINISH_REASON_ERROR",
    "TURN_FINISH_REASON_FAILED",
    "TURN_SSE_DONE_FRAME",
    "TURN_TEMP_CHAT_PREFIXES",
    "TURN_SYSTEM_EVENT_CHAT_CLONED",
    "TURN_LEGACY_SIO_META_MAP",
    "TURN_REFERENCED_HOST_DAOS",
    # Bloc 1
    "is_temporary_chat_id",
    "is_saved_chat_id",
    "get_temporary_chat_session_id",
    "get_chat_turn_lock",
    # Bloc 2
    "LiveTurnBuffer",
    "EchoTurnRegistry",
    "get_turn_registry",
    "translate_legacy_socket_event_to_wm",
    "wire_turn_engine_to_host_runtime",
    # Bloc 3
    "parse_duration",
    "is_string_allowed",
    "get_output_text",
    "get_last_user_message",
    "add_or_update_system_message",
    "prompt_template",
    "replace_prompt_variable",
    "replace_messages_variable",
    "title_generation_template",
    "tags_generation_template",
    "follow_up_generation_template",
    "image_prompt_generation_template",
    "emoji_generation_template",
    "autocomplete_generation_template",
    "query_generation_template",
    "apply_model_controls",
    "apply_model_params_to_body_openai",
    "apply_system_prompt_to_body",
    "get_task_model_id",
    "normalize_messages_for_model",
    "convert_output_to_messages",
    "process_messages_with_output",
    "sanitize_tool_pairs",
    # Bloc 4
    "FilterContext",
    "FilterEntry",
    "resolve_filter_priority",
    "resolve_filter_pipeline",
    "process_filter_functions",
    "merge_model_tools_and_purge_skills",
    # Bloc 5
    "get_function_models",
    "invoke_function_pipe",
    "run_fast_track_task",
    # Bloc 6
    "parse_arguments",
    "normalize_arguments",
    "prepare_tool_call",
    "tool_repetition_error",
    "split_tool_calls",
    "recover_tool_calls",
    "final_answer_payload",
    "resolve_tool_approval_mode",
    "tool_permission_fingerprint",
    "requires_tool_approval",
    "ResolveToolCallForm",
    "pending_tool_calls",
    "complete_tool_call",
    "resolve_tool_call_output",
    "build_tool_approval_resume_payload",
    "pause_for_tool_approval",
    "execute_tool_calls_batch",
    "resume_tool_calls",
    # Bloc 7
    "get_image_url_from_base64",
    "get_file_url_from_base64",
    "convert_markdown_base64_images",
    "validate_remote_file_url",
    "externalize_embed_html",
    "process_tool_result",
    # Bloc 8
    "get_response_delta_key",
    "handle_responses_streaming_event",
    "DeltaAccumulator",
    "detect_provider_stream_error",
    "format_openai_sse_chunk",
    "format_openai_sse_done",
    "stream_openai_sse_chunks",
    "build_openai_completion_response",
    # Bloc 9
    "create_turn_event_emitter",
    "create_turn_event_caller",
    "register_post_turn_drain_hook",
    "background_tasks_handler",
    "run_chat_turn",
    "run_chat_completion_internal",
    "register_turn_engine_on_app",
    # Bloc 10
    "execute_chat_action",
    "NotificationEventSink",
    "EchoSystemEventBus",
    "get_system_event_bus",
]


# ---------------------------------------------------------------------------
# Helpers internes communs
# ---------------------------------------------------------------------------


def _extract_user_field(user: Any, field_name: str, default: Any = "") -> Any:
    if user is None:
        return default
    if isinstance(user, dict):
        return user.get(field_name, default)
    return getattr(user, field_name, default)


def _user_to_dict(user: Any) -> dict[str, Any]:
    if user is None:
        return {}
    if isinstance(user, dict):
        return dict(user)
    if hasattr(user, "model_dump"):
        try:
            dumped = user.model_dump()
            if isinstance(dumped, dict):
                return dumped
        except Exception:
            pass
    result: dict[str, Any] = {}
    for key in ("id", "name", "email", "role", "bio", "gender", "settings", "info"):
        val = getattr(user, key, None)
        if val is not None:
            result[key] = val
    return result


def _hydrate_instance_valves(instance: Any, valves_data: Optional[dict[str, Any]]) -> None:
    if instance is None or valves_data is None or not isinstance(valves_data, dict):
        return
    valves_cls = getattr(instance, "Valves", None)
    if valves_cls is not None and callable(valves_cls):
        try:
            instance.valves = valves_cls(**valves_data)
            return
        except Exception:
            try:
                validated = validate_valves(instance, valves_data)
                instance.valves = valves_cls(**validated)
                return
            except Exception as exc:
                logger.warning("Hydratation Valves impossible sur %r: %s", instance, exc)
    current = getattr(instance, "valves", None)
    if isinstance(current, BaseModel):
        try:
            instance.valves = type(current)(**valves_data)
        except Exception:
            pass
    elif isinstance(current, dict):
        merged = dict(current)
        merged.update(valves_data)
        instance.valves = merged


def _hydrate_user_valves(instance: Any, user_valves_data: Optional[dict[str, Any]]) -> Any:
    if instance is None:
        return user_valves_data
    user_valves_cls = getattr(instance, "UserValves", None)
    if user_valves_cls is None or not callable(user_valves_cls):
        return user_valves_data
    payload = user_valves_data if isinstance(user_valves_data, dict) else {}
    try:
        return user_valves_cls(**payload)
    except Exception as exc:
        logger.warning("Hydratation UserValves impossible sur %r: %s", instance, exc)
        try:
            return user_valves_cls()
        except Exception:
            return payload


def _filter_callable_kwargs(fn: Callable[..., Any], candidate_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Ne transmet que les paramètres explicitement acceptés par la signature cible."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return dict(candidate_kwargs)
    has_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if has_var_kw:
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _resolve_chat_id_arg(redis_or_chat_id: Any, chat_id: Optional[str]) -> str:
    """Compatibilité 1-ou-2 args HostRuntime: (chat_id) ou (redis, chat_id)."""
    if chat_id is not None:
        return str(chat_id or "")
    return str(redis_or_chat_id or "")


def _is_truthy_env_or_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _safe_json_loads(raw: Any, default: Any = None) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return default
    text = raw.strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except Exception:
        return default


def _extract_error_message(error_obj: Any) -> str:
    if error_obj is None:
        return ""
    if isinstance(error_obj, str):
        return error_obj.strip()
    if isinstance(error_obj, dict):
        for key in ("content", "message", "detail", "error"):
            val = error_obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, dict):
                nested = _extract_error_message(val)
                if nested:
                    return nested
        return json.dumps(error_obj, ensure_ascii=False)
    return str(error_obj).strip()


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in {"text", "output_text", "input_text"}:
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _decode_data_uri(data_uri: str) -> Optional[tuple[bytes, str, str]]:
    if not isinstance(data_uri, str):
        return None
    match = TURN_BASE64_DATA_URI_RE.match(data_uri.strip())
    if not match:
        return None
    mime = match.group("mime").lower()
    raw_b64 = re.sub(r"\s+", "", match.group("data"))
    try:
        payload = base64.b64decode(raw_b64, validate=False)
    except Exception:
        return None
    ext = TURN_MIME_TO_EXT.get(mime, TURN_DEFAULT_EXTENSION)
    return payload, mime, ext


# ---------------------------------------------------------------------------
# Bloc 1 — Verrous de Tour & Identifiants Chat (F-D2-09)
# ---------------------------------------------------------------------------


def is_temporary_chat_id(chat_id: Optional[str]) -> bool:
    """Indique si chat_id désigne un chat temporaire ou local non persisté."""
    return isinstance(chat_id, str) and chat_id.startswith(TURN_TEMP_CHAT_PREFIXES)


def is_saved_chat_id(chat_id: Optional[str]) -> bool:
    """Aligné strictement sur echo_host_store.is_saved_chat_id."""
    return _host_is_saved_chat_id(chat_id)


def get_temporary_chat_session_id(chat_id: Optional[str]) -> Optional[str]:
    """Extrait l'identifiant de session/client d'un chat temporaire (`temporary:<sid>:...`)."""
    if not is_temporary_chat_id(chat_id):
        return None
    parts = str(chat_id).split(":", 2)
    if len(parts) >= 2 and parts[1].strip():
        return parts[1].strip()
    return None


def get_chat_turn_lock(chat_id: str) -> asyncio.Lock:
    """Retourne un verrou asyncio unique par chat_id stocké en WeakValueDictionary."""
    key = str(chat_id or "")
    with _CHAT_LOCK_GUARD:
        lock = _CHAT_TURN_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _CHAT_TURN_LOCKS[key] = lock
        return lock


# ---------------------------------------------------------------------------
# Bloc 2 — EchoTurnRegistry & Pont HostRuntime / sio_proxy (F-D2-08)
# ---------------------------------------------------------------------------


@dataclass
class LiveTurnBuffer:
    """Tampon temps réel d'un tour actif exposé à chat_join et aux lecteurs live."""

    task_id: str
    chat_id: str
    message_id: str
    content: str = ""
    output: list[dict[str, Any]] = field(default_factory=list)
    status_history: list[dict[str, Any]] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    def to_stream_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "chat_id": self.chat_id,
            "message_id": self.message_id,
            "content": self.content,
            "output": copy.deepcopy(self.output),
            "status_history": copy.deepcopy(self.status_history),
            "updated_at": self.updated_at,
        }


class EchoTurnRegistry:
    """Registre souverain en mémoire des tâches de tour actives et tampons de streaming."""

    def __init__(self) -> None:
        self.active_tasks: dict[str, asyncio.Task[Any]] = {}
        self.chat_tasks: dict[str, list[str]] = {}
        self.live_buffers: dict[str, LiveTurnBuffer] = {}

    def _detach_task(self, task_id: str, chat_id: Optional[str] = None) -> None:
        self.active_tasks.pop(task_id, None)
        target_chats = [chat_id] if chat_id is not None else list(self.chat_tasks.keys())
        for cid in target_chats:
            ids = self.chat_tasks.get(cid)
            if not ids:
                continue
            filtered = [tid for tid in ids if tid != task_id]
            if filtered:
                self.chat_tasks[cid] = filtered
            else:
                self.chat_tasks.pop(cid, None)

    def create_turn_task(
        self,
        chat_id: str,
        coro: Coroutine[Any, Any, Any],
        *,
        task_id: Optional[str] = None,
    ) -> tuple[str, asyncio.Task[Any]]:
        """Crée, enregistre et surveille une asyncio.Task rattachée à chat_id."""
        tid = str(task_id or uuid.uuid4().hex)
        cid = str(chat_id or "")
        task: asyncio.Task[Any] = asyncio.create_task(coro, name=f"echo-turn:{tid}")
        self.active_tasks[tid] = task
        bucket = self.chat_tasks.setdefault(cid, [])
        if tid not in bucket:
            bucket.append(tid)

        def _on_done(_finished: asyncio.Task[Any]) -> None:
            self._detach_task(tid, cid)
            self.live_buffers.pop(tid, None)

        task.add_done_callback(_on_done)
        return tid, task

    async def stop_task(
        self,
        task_id: str,
        *,
        timeout: float = TURN_TASK_CANCEL_TIMEOUT_SEC,
    ) -> bool:
        """Annule proprement une tâche active avec timeout borné et purge ses tampons."""
        tid = str(task_id or "")
        task = self.active_tasks.get(tid)
        self.live_buffers.pop(tid, None)
        if task is None:
            self._detach_task(tid)
            return False
        if not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception as exc:
                logger.debug("Exception interceptée à l'annulation de la tâche %s: %s", tid, exc)
        self._detach_task(tid)
        self.live_buffers.pop(tid, None)
        return True

    async def stop_chat_tasks(
        self,
        chat_id: str,
        *,
        timeout: float = TURN_TASK_CANCEL_TIMEOUT_SEC,
    ) -> int:
        """Annule toutes les tâches rattachées à chat_id."""
        cid = str(chat_id or "")
        task_ids = list(self.chat_tasks.get(cid, ()))
        stopped = 0
        for tid in task_ids:
            if await self.stop_task(tid, timeout=timeout):
                stopped += 1
        self.chat_tasks.pop(cid, None)
        stale_bufs = [tid for tid, buf in self.live_buffers.items() if buf.chat_id == cid]
        for tid in stale_bufs:
            self.live_buffers.pop(tid, None)
        return stopped

    async def stop_item_tasks(
        self,
        redis_or_chat_id: Any,
        chat_id: Optional[str] = None,
        *,
        timeout: float = TURN_TASK_CANCEL_TIMEOUT_SEC,
    ) -> int:
        """Adaptateur compatible 1-ou-2 args `(chat_id)` ou `(redis, chat_id)`."""
        cid = _resolve_chat_id_arg(redis_or_chat_id, chat_id)
        return await self.stop_chat_tasks(cid, timeout=timeout)

    async def has_active_tasks(
        self,
        redis_or_chat_id: Any,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Adaptateur HostRuntime compatible 1-ou-2 args."""
        cid = _resolve_chat_id_arg(redis_or_chat_id, chat_id)
        for tid in list(self.chat_tasks.get(cid, ())):
            task = self.active_tasks.get(tid)
            if task is not None and not task.done():
                return True
        for buf in self.live_buffers.values():
            if buf.chat_id == cid:
                return True
        return False

    def append_live_delta(
        self,
        task_id: str,
        chat_id: str,
        message_id: str,
        delta_text: str = "",
        *,
        output_items: Optional[list[dict[str, Any]]] = None,
        status_event: Optional[dict[str, Any]] = None,
    ) -> LiveTurnBuffer:
        """Cumule le flux texte, les items output et les statuts persistables (major/error)."""
        tid = str(task_id or "")
        buf = self.live_buffers.get(tid)
        if buf is None:
            buf = LiveTurnBuffer(
                task_id=tid,
                chat_id=str(chat_id or ""),
                message_id=str(message_id or ""),
            )
            self.live_buffers[tid] = buf
        if chat_id:
            buf.chat_id = str(chat_id)
        if message_id:
            buf.message_id = str(message_id)
        if delta_text:
            buf.content += str(delta_text)
        if output_items:
            buf.output.extend(copy.deepcopy(item) for item in output_items)
        if isinstance(status_event, dict):
            raw_kind = str(status_event.get("kind") or "")
            norm_kind = TURN_STATUS_KIND_ALIASES.get(raw_kind, raw_kind)
            if norm_kind in TURN_PERSISTED_STATUS_KINDS:
                buf.status_history.append(copy.deepcopy(status_event))
        buf.updated_at = time.time()
        return buf

    def clear_live_buffer(self, task_id: str) -> None:
        self.live_buffers.pop(str(task_id or ""), None)

    async def get_live_streams_by_chat_id(
        self,
        redis_or_chat_id: Any,
        chat_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Adaptateur HostRuntime / WindowManager compatible 1-ou-2 args."""
        cid = _resolve_chat_id_arg(redis_or_chat_id, chat_id)
        return [
            buf.to_stream_dict()
            for buf in self.live_buffers.values()
            if buf.chat_id == cid
        ]

    def list_tasks(self) -> list[str]:
        return [tid for tid, task in self.active_tasks.items() if not task.done()]

    def list_task_ids_by_item_id(self, chat_id: str) -> list[str]:
        cid = str(chat_id or "")
        return [
            tid
            for tid in list(self.chat_tasks.get(cid, ()))
            if tid in self.active_tasks and not self.active_tasks[tid].done()
        ]

    def reset(self) -> None:
        for task in list(self.active_tasks.values()):
            if not task.done():
                task.cancel()
        self.active_tasks.clear()
        self.chat_tasks.clear()
        self.live_buffers.clear()


def get_turn_registry() -> EchoTurnRegistry:
    """Retourne le singleton global EchoTurnRegistry."""
    global _TURN_REGISTRY_INSTANCE
    if _TURN_REGISTRY_INSTANCE is None:
        with _TURN_REGISTRY_LOCK:
            if _TURN_REGISTRY_INSTANCE is None:
                _TURN_REGISTRY_INSTANCE = EchoTurnRegistry()
    return _TURN_REGISTRY_INSTANCE


async def translate_legacy_socket_event_to_wm(
    event: str,
    data: Any,
    room: Optional[str] = None,
    *,
    wm: Any = None,
    **kwargs: Any,
) -> int:
    """Traduit les émissions historiques `sio_proxy.emit` vers les trames V7 WindowManager."""
    del kwargs
    if not isinstance(room, str) or not room.startswith(TURN_USER_ROOM_PREFIX):
        return 0
    uid = room[len(TURN_USER_ROOM_PREFIX) :].strip()
    if not uid:
        return 0
    manager = wm if wm is not None else get_window_manager()
    payload = data if isinstance(data, dict) else {}
    inner = payload.get("data") if isinstance(payload.get("data"), dict) else None
    inner_type = str(inner.get("type") or "") if inner is not None else ""
    chat_id = str(payload.get("chat_id") or "")
    message_id = payload.get("message_id")
    msg_id_opt = str(message_id) if message_id else None

    effective_type = inner_type or str(event or "")
    if effective_type == "chat:list":
        meta_data = inner.get("data") if inner is not None and isinstance(inner.get("data"), dict) else (inner or payload)
        return await manager.emit_turn_meta(
            uid,
            chat_id,
            "list",
            meta_data if isinstance(meta_data, dict) else {"value": meta_data},
            message_id=msg_id_opt,
        )
    if effective_type == "chat:message:error":
        err_data = inner.get("data") if inner is not None else payload.get("error")
        if not isinstance(err_data, dict):
            err_data = {"error": {"content": _extract_error_message(err_data)}}
        return await manager.emit_turn_meta(
            uid,
            chat_id,
            "error",
            err_data,
            message_id=msg_id_opt,
        )
    if effective_type in TURN_LEGACY_SIO_META_MAP:
        sub_type = TURN_LEGACY_SIO_META_MAP[effective_type]
        if sub_type in ECHO_WM_TURN_META_SUBTYPES:
            raw_meta = inner.get("data") if inner is not None else payload.get("data")
            if isinstance(raw_meta, dict):
                meta_dict = dict(raw_meta)
            elif raw_meta is not None:
                meta_dict = {"value": raw_meta}
            else:
                meta_dict = dict(inner or payload)
            return await manager.emit_turn_meta(
                uid,
                chat_id,
                sub_type,
                meta_dict,
                message_id=msg_id_opt,
            )
    if effective_type == TURN_LEGACY_SIO_STATUS_EVENT:
        st_data = inner.get("data") if inner is not None and isinstance(inner.get("data"), dict) else (inner or {})
        raw_kind = str(st_data.get("kind") or ("major" if st_data.get("done") else "running"))
        norm_kind = TURN_STATUS_KIND_ALIASES.get(raw_kind, raw_kind)
        return await manager.emit_turn_status(
            uid,
            chat_id,
            msg_id_opt or "",
            description=str(st_data.get("description") or ""),
            done=bool(st_data.get("done", False)),
            hidden=bool(st_data.get("hidden", False)),
            kind=norm_kind,
        )
    if effective_type in TURN_LEGACY_SIO_DELTA_EVENTS:
        delta_data = inner.get("data") if inner is not None and isinstance(inner.get("data"), dict) else (inner or payload)
        delta_kind = "completion" if effective_type == "chat:completion" else "text"
        return await manager.emit_turn_delta(
            uid,
            chat_id,
            msg_id_opt or "",
            delta_kind=delta_kind,
            content=delta_data.get("content") if isinstance(delta_data, dict) else None,
            choices=delta_data.get("choices") if isinstance(delta_data, dict) else None,
            output=delta_data.get("output") if isinstance(delta_data, dict) else None,
            usage=delta_data.get("usage") if isinstance(delta_data, dict) else None,
            done=bool(delta_data.get("done", False)) if isinstance(delta_data, dict) else False,
            finish_reason=delta_data.get("finish_reason") if isinstance(delta_data, dict) else None,
            error=delta_data.get("error") if isinstance(delta_data, dict) else None,
        )
    if isinstance(data, dict):
        return await manager.send_to_user(uid, data)
    return 0


def wire_turn_engine_to_host_runtime(
    *,
    registry: Optional[EchoTurnRegistry] = None,
    wm: Any = None,
    app: Any = None,
) -> None:
    """Branche EchoTurnRegistry et le traducteur sio_proxy sur HostRuntime et WindowManager."""
    reg = registry if registry is not None else get_turn_registry()
    manager = wm if wm is not None else get_window_manager()

    async def _emit_cb(event: str, data: Any, room: Optional[str] = None, **kwargs: Any) -> int:
        return await translate_legacy_socket_event_to_wm(event, data, room=room, wm=manager, **kwargs)

    HostRuntime.register(
        app=app,
        has_active_tasks=reg.has_active_tasks,
        get_response_streams_by_chat_id=reg.get_live_streams_by_chat_id,
        get_pending_socket_interaction_chat_ids=manager.get_pending_interaction_chat_ids,
        emit_socket_event=_emit_cb,
    )
    if hasattr(manager, "set_live_streams_provider"):
        manager.set_live_streams_provider(reg.get_live_streams_by_chat_id)


# ---------------------------------------------------------------------------
# Bloc 3 — Utilitaires Messages, Variables, Anti-Injection & Suture (F-D2-11, F-D2-16)
# ---------------------------------------------------------------------------


def parse_duration(duration: Optional[str]) -> Optional[timedelta]:
    """Parse une durée compacte (`30s`, `5m`, `2h`, `1d`, `1w` ou `-1` -> None)."""
    if duration is None:
        return None
    raw = str(duration).strip().lower()
    if not raw or raw == TURN_DEFAULT_DURATION_INFINITE:
        return None
    matches = TURN_DURATION_TOKEN_RE.findall(raw)
    if not matches:
        return None
    total_seconds = 0
    for amount_str, unit in matches:
        total_seconds += int(amount_str) * TURN_DURATION_UNIT_SECONDS[unit.lower()]
    return timedelta(seconds=total_seconds)


def is_string_allowed(value: str, filter_list: Sequence[str]) -> bool:
    """Évalue une liste de règles wildcard/exclusion (`!motif` prioritaire)."""
    if not filter_list:
        return True
    target = str(value or "").strip().lower()
    allow_rules: list[str] = []
    for raw_rule in filter_list:
        rule = str(raw_rule or "").strip().lower()
        if not rule:
            continue
        if rule.startswith("!"):
            blocked = rule[1:].strip()
            if blocked and (blocked == "*" or blocked == target or blocked in target):
                return False
        else:
            allow_rules.append(rule)
    if not allow_rules:
        return True
    return any(rule == "*" or rule == target or rule in target for rule in allow_rules)


def get_output_text(output_items: Sequence[dict[str, Any]]) -> str:
    """Extrait le texte cumulé des items de type `message` / `output_text`."""
    parts: list[str] = []
    for item in output_items or ():
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "message":
            content = item.get("content")
            parts.append(_extract_message_text(content))
        elif item_type == "output_text":
            parts.append(str(item.get("text") or ""))
    return "".join(parts)


def get_last_user_message(messages: Sequence[dict[str, Any]]) -> Optional[str]:
    """Retourne le texte du dernier message utilisateur."""
    for msg in reversed(list(messages or ())):
        if isinstance(msg, dict) and msg.get("role") == "user":
            return _extract_message_text(msg.get("content"))
    return None


def add_or_update_system_message(
    content: str,
    messages: list[dict[str, Any]],
    *,
    append: bool = False,
) -> list[dict[str, Any]]:
    """Ajoute, remplace ou concatène le message système en tête de liste."""
    if not content:
        return messages
    if messages and isinstance(messages[0], dict) and messages[0].get("role") == "system":
        existing = _extract_message_text(messages[0].get("content"))
        messages[0] = {
            **messages[0],
            "role": "system",
            "content": f"{existing}\n{content}" if (append and existing) else content,
        }
    else:
        messages.insert(0, {"role": "system", "content": content})
    return messages


async def prompt_template(
    template: str,
    user: Optional[Any] = None,
    *,
    extra_variables: Optional[dict[str, Any]] = None,
) -> str:
    """Résout les variables système et profil utilisateur dans un template de prompt."""
    if not isinstance(template, str) or not template:
        return str(template or "")
    now_utc = datetime.now(timezone.utc)
    user_info = _extract_user_field(user, "info", {})
    if not isinstance(user_info, dict):
        user_info = {}
    user_settings = _extract_user_field(user, "settings", {})
    if not isinstance(user_settings, dict):
        user_settings = {}
    ui_settings = user_settings.get("ui") if isinstance(user_settings.get("ui"), dict) else {}

    replacements: dict[str, str] = {
        "{{USER_NAME}}": str(_extract_user_field(user, "name", "") or "User"),
        "{{USER_LANGUAGE}}": str(
            user_info.get("language") or ui_settings.get("language") or "fr"
        ),
        "{{USER_LOCATION}}": str(user_info.get("location") or ""),
        "{{USER_BIO}}": str(_extract_user_field(user, "bio", "") or user_info.get("bio") or ""),
        "{{USER_GENDER}}": str(
            _extract_user_field(user, "gender", "") or user_info.get("gender") or ""
        ),
        "{{CURRENT_DATETIME}}": now_utc.strftime("%Y-%m-%d %H:%M:%S"),
        "{{CURRENT_DATE}}": now_utc.strftime("%Y-%m-%d"),
        "{{CURRENT_TIME}}": now_utc.strftime("%H:%M:%S"),
        "{{CURRENT_WEEKDAY}}": now_utc.strftime("%A"),
        "{{CURRENT_TIMEZONE}}": "UTC",
    }
    if extra_variables:
        for key, value in extra_variables.items():
            token = key if (key.startswith("{{") and key.endswith("}}")) else f"{{{{{key}}}}}"
            replacements[token] = str(value if value is not None else "")

    rendered = template
    for token, value in replacements.items():
        if token in rendered:
            rendered = rendered.replace(token, value)
    return rendered


def replace_prompt_variable(template: str, prompt: str) -> str:
    """Remplace {{PROMPT}} par la saisie utilisateur brute (sans ré-évaluation de variables)."""
    return str(template or "").replace(TURN_TASK_PLACEHOLDER_PROMPT, str(prompt or ""))


def replace_messages_variable(template: str, messages: Sequence[dict[str, Any]]) -> str:
    """Remplace {{MESSAGES}} par une sérialisation lisible de l'historique."""
    lines: list[str] = []
    for msg in messages or ():
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").upper()
        content = _extract_message_text(msg.get("content"))
        lines.append(f"{role}: {content}")
    rendered_messages = "\n".join(lines)
    return str(template or "").replace(TURN_TASK_PLACEHOLDER_MESSAGES, rendered_messages)


# BLQ-13 (anti-injection stricte) : dans les 7 générateurs ci-dessous,
# `await prompt_template(template, user)` DOIT impérativement précéder toute
# interpolation de données utilisateur (`replace_prompt_variable`,
# `replace_messages_variable` ou `{{TYPE}}`), afin qu'un jeton `{{USER_NAME}}`
# présent dans un message utilisateur ne soit jamais ré-interprété.


async def title_generation_template(
    template: str,
    messages: Sequence[dict[str, Any]],
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    template = replace_messages_variable(template, messages)
    return replace_prompt_variable(template, get_last_user_message(messages) or "")


async def tags_generation_template(
    template: str,
    messages: Sequence[dict[str, Any]],
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    template = replace_messages_variable(template, messages)
    return replace_prompt_variable(template, get_last_user_message(messages) or "")


async def follow_up_generation_template(
    template: str,
    messages: Sequence[dict[str, Any]],
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    template = replace_messages_variable(template, messages)
    return replace_prompt_variable(template, get_last_user_message(messages) or "")


async def image_prompt_generation_template(
    template: str,
    messages: Sequence[dict[str, Any]],
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    template = replace_messages_variable(template, messages)
    return replace_prompt_variable(template, get_last_user_message(messages) or "")


async def emoji_generation_template(
    template: str,
    prompt: str,
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    return replace_prompt_variable(template, prompt)


async def autocomplete_generation_template(
    template: str,
    prompt: str,
    messages: Optional[Sequence[dict[str, Any]]] = None,
    autocomplete_type: Optional[str] = None,
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    template = template.replace(TURN_TASK_PLACEHOLDER_TYPE, str(autocomplete_type or ""))
    template = replace_messages_variable(template, messages or ())
    return replace_prompt_variable(template, prompt)


async def query_generation_template(
    template: str,
    messages: Sequence[dict[str, Any]],
    user: Optional[Any] = None,
) -> str:
    template = await prompt_template(template, user)
    template = replace_messages_variable(template, messages)
    return replace_prompt_variable(template, get_last_user_message(messages) or "")


def apply_model_controls(
    body: dict[str, Any],
    model_info: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Applique les paramètres par défaut du modèle sans écraser la requête explicite."""
    out = dict(body)
    if not isinstance(model_info, dict):
        return out
    meta = model_info.get("meta") if isinstance(model_info.get("meta"), dict) else {}
    info = model_info.get("info") if isinstance(model_info.get("info"), dict) else {}
    params = info.get("params") if isinstance(info.get("params"), dict) else model_info.get("params")
    if isinstance(params, dict):
        for key in TURN_OPENAI_PARAM_KEYS:
            if key in params and key not in out and params[key] is not None:
                out[key] = params[key]
    capabilities = meta.get("capabilities")
    if isinstance(capabilities, dict):
        out.setdefault("capabilities", dict(capabilities))
    return out


def apply_model_params_to_body_openai(
    params: Optional[dict[str, Any]],
    body: dict[str, Any],
) -> dict[str, Any]:
    """Projette les paramètres OpenAI supportés depuis `params` dans `body`."""
    out = dict(body)
    if not isinstance(params, dict):
        return out
    for key in TURN_OPENAI_PARAM_KEYS:
        if key in params and params[key] is not None:
            out.setdefault(key, params[key])
    if "num_ctx" in params and "max_tokens" not in out:
        try:
            out["max_tokens"] = int(params["num_ctx"])
        except (TypeError, ValueError):
            pass
    return out


def apply_system_prompt_to_body(
    system: Optional[str],
    body: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
    user: Optional[Any] = None,
) -> dict[str, Any]:
    """Injecte un prompt système en tête de `body['messages']` sans muter l'original."""
    del metadata, user
    if not system:
        return dict(body)
    out = dict(body)
    messages = list(out.get("messages") or [])
    out["messages"] = add_or_update_system_message(str(system), messages, append=True)
    return out


def get_task_model_id(
    default_model_id: str,
    task_model: Optional[str] = None,
    task_model_external: Optional[str] = None,
    models: Optional[dict[str, Any]] = None,
) -> str:
    """Sélectionne le modèle de tâche arrière-plan disponible."""
    available = models if isinstance(models, dict) else {}
    for candidate in (task_model, task_model_external):
        cid = str(candidate or "").strip()
        if cid and (not available or cid in available):
            return cid
    return str(default_model_id or TURN_ORCHESTRATOR_MODEL_ID)


def _is_image_file_entry(file_entry: dict[str, Any]) -> bool:
    if not isinstance(file_entry, dict):
        return False
    mime = str(
        file_entry.get("content_type")
        or (file_entry.get("meta") or {}).get("content_type")
        or file_entry.get("type")
        or ""
    ).lower()
    if mime.startswith("image/"):
        return True
    url = str(file_entry.get("url") or "")
    return url.startswith(TURN_IMAGE_DATA_URI_PREFIX)


def normalize_messages_for_model(
    messages: list[dict[str, Any]],
    *,
    model_id: str = "",
    current_user_files: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """Normalise les messages et préserve les marqueurs de suture bit-perfect.

    Hook `[ECHO-V6-HOOK] middleware.py:2130` : lorsque `model_id` est
    `echo_orchestrator`, les fichiers uploadés portant un `id` sur le message
    utilisateur courant ne sont JAMAIS injectés en `image_url` afin de laisser
    l'orchestrateur traiter les pièces jointes via son propre pipeline RAG/Vault.
    """
    normalized: list[dict[str, Any]] = []
    for msg in messages or ():
        if not isinstance(msg, dict):
            continue
        item = copy.deepcopy(msg)
        role = str(item.get("role") or "user")
        item["role"] = role
        # Monoculture Gemini : un message assistant portant tool_calls garde content=""
        if role == "assistant" and item.get("tool_calls") and item.get("content") is None:
            item["content"] = ""
        # Préservation explicite des marqueurs bit-perfect
        for marker in ("_echo_turn_asst_id", "_echo_turn_asst_ts", "_echo_user_msg_parent_id"):
            if marker in msg:
                item[marker] = msg[marker]
        normalized.append(item)

    if not current_user_files:
        return normalized

    last_user_idx: Optional[int] = None
    for idx in range(len(normalized) - 1, -1, -1):
        if normalized[idx].get("role") == "user":
            last_user_idx = idx
            break
    if last_user_idx is None:
        return normalized

    is_orchestrator = str(model_id or "").strip() == TURN_ORCHESTRATOR_MODEL_ID
    image_parts: list[dict[str, Any]] = []
    for file_entry in current_user_files:
        if not isinstance(file_entry, dict):
            continue
        if is_orchestrator and file_entry.get("id"):
            continue
        if not _is_image_file_entry(file_entry):
            continue
        url = str(file_entry.get("url") or "").strip()
        if not url:
            continue
        if url.startswith(TURN_IMAGE_DATA_URI_PREFIX) or validate_remote_file_url(url):
            image_parts.append({"type": "image_url", "image_url": {"url": url}})

    if image_parts:
        target = normalized[last_user_idx]
        content = target.get("content")
        if isinstance(content, list):
            target["content"] = [*content, *image_parts]
        else:
            target["content"] = [{"type": "text", "text": str(content or "")}, *image_parts]

    return normalized


def convert_output_to_messages(
    output_items: Sequence[dict[str, Any]],
    *,
    assistant_message_id: Optional[str] = None,
    assistant_ts: Optional[int | float] = None,
) -> list[dict[str, Any]]:
    """Convertit des items `message` / `function_call` / `function_call_output` en messages OpenAI.

    Les messages assistant porteurs de `tool_calls` reçoivent systématiquement
    `content=""` (jamais `None`) pour préserver la monoculture Gemini et portent
    les marqueurs de suture `_echo_turn_asst_id` et `_echo_turn_asst_ts`.
    """
    messages: list[dict[str, Any]] = []
    pending_tool_calls: list[dict[str, Any]] = []

    def _flush_pending_calls() -> None:
        nonlocal pending_tool_calls
        if not pending_tool_calls:
            return
        asst_msg: dict[str, Any] = {
            "role": "assistant",
            "content": "",
            "tool_calls": list(pending_tool_calls),
        }
        if assistant_message_id is not None:
            asst_msg["_echo_turn_asst_id"] = assistant_message_id
        if assistant_ts is not None:
            asst_msg["_echo_turn_asst_ts"] = assistant_ts
        messages.append(asst_msg)
        pending_tool_calls = []

    for item in output_items or ():
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("type") or "")
        if item_type == "function_call":
            call_id = str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:12]}")
            raw_args = item.get("arguments", TURN_TOOL_DEFAULT_ARGS_JSON)
            if isinstance(raw_args, dict):
                args_str = json.dumps(raw_args, ensure_ascii=False)
            else:
                args_str = str(raw_args or TURN_TOOL_DEFAULT_ARGS_JSON)
            pending_tool_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": str(item.get("name") or ""),
                        "arguments": args_str,
                    },
                }
            )
            continue

        _flush_pending_calls()

        if item_type == "function_call_output":
            call_id = str(item.get("call_id") or item.get("tool_call_id") or "")
            raw_out = item.get("output")
            out_str = (
                raw_out
                if isinstance(raw_out, str)
                else json.dumps(raw_out, ensure_ascii=False)
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": out_str,
                }
            )
        elif item_type == "message":
            msg_obj: dict[str, Any] = {
                "role": str(item.get("role") or "assistant"),
                "content": _extract_message_text(item.get("content")),
            }
            if msg_obj["role"] == "assistant":
                if assistant_message_id is not None:
                    msg_obj["_echo_turn_asst_id"] = assistant_message_id
                if assistant_ts is not None:
                    msg_obj["_echo_turn_asst_ts"] = assistant_ts
            messages.append(msg_obj)

    _flush_pending_calls()
    return messages


def process_messages_with_output(
    messages: list[dict[str, Any]],
    output_items: Sequence[dict[str, Any]],
    *,
    assistant_message_id: Optional[str] = None,
    assistant_ts: Optional[int | float] = None,
) -> list[dict[str, Any]]:
    """Concatène les messages existants et la projection assainie de `output_items`."""
    combined = [copy.deepcopy(m) for m in (messages or ()) if isinstance(m, dict)]
    projected = convert_output_to_messages(
        output_items,
        assistant_message_id=assistant_message_id,
        assistant_ts=assistant_ts,
    )
    combined.extend(projected)
    return sanitize_tool_pairs(combined)


def sanitize_tool_pairs(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Garantit l'appariement strict `assistant.tool_calls` <-> `role=tool`.

    Supprime les résultats `role=tool` orphelins et les `tool_calls` sans réponse,
    en conservant systématiquement `content=""` sur les messages assistant avec appels.
    """
    if not messages:
        return []
    tool_result_ids: set[str] = {
        str(m.get("tool_call_id") or "")
        for m in messages
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id")
    }
    valid_call_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []

    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = copy.deepcopy(raw)
        role = msg.get("role")
        if role == "assistant" and isinstance(msg.get("tool_calls"), list):
            kept_calls = [
                tc
                for tc in msg["tool_calls"]
                if isinstance(tc, dict) and str(tc.get("id") or "") in tool_result_ids
            ]
            if kept_calls:
                msg["tool_calls"] = kept_calls
                if msg.get("content") is None:
                    msg["content"] = ""
                for tc in kept_calls:
                    valid_call_ids.add(str(tc.get("id") or ""))
                cleaned.append(msg)
            else:
                msg.pop("tool_calls", None)
                if msg.get("content") is not None and str(msg.get("content")):
                    cleaned.append(msg)
        elif role == "tool":
            tcid = str(msg.get("tool_call_id") or "")
            if tcid and tcid in valid_call_ids:
                cleaned.append(msg)
        else:
            cleaned.append(msg)
    return cleaned


# ---------------------------------------------------------------------------
# Bloc 4 — Pipeline Filtres Inlet / Outlet (F-D2-10, F-D2-16)
# ---------------------------------------------------------------------------


@dataclass
class FilterContext:
    request: Any
    user: Optional[dict[str, Any]]
    metadata: dict[str, Any]
    event_emitter: Optional[Callable[..., Any]]
    event_call: Optional[Callable[..., Any]]
    model: Optional[dict[str, Any]] = None
    chat_id: str = ""
    message_id: str = ""
    enabled_filter_ids: set[str] = field(default_factory=set)


@dataclass
class FilterEntry:
    filter_id: str
    instance: Any
    priority: int = TURN_DEFAULT_FILTER_PRIORITY
    toggle: bool = False
    file_handler: bool = False
    valves: Optional[dict[str, Any]] = None
    user_valves_data: Optional[dict[str, Any]] = None
    is_active: bool = True
    is_global: bool = False


def resolve_filter_priority(
    instance: Any,
    valves_override: Optional[dict[str, Any]] = None,
) -> int:
    """Résout la priorité numérique d'un filtre depuis ses valves."""
    if isinstance(valves_override, dict) and "priority" in valves_override:
        try:
            return int(valves_override["priority"])
        except (TypeError, ValueError):
            pass
    valves = getattr(instance, "valves", None)
    if valves is not None:
        raw = valves.get("priority") if isinstance(valves, dict) else getattr(valves, "priority", None)
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                pass
    return TURN_DEFAULT_FILTER_PRIORITY


def resolve_filter_pipeline(
    filter_entries: Sequence[FilterEntry],
    *,
    enabled_filter_ids: Optional[Iterable[str]] = None,
    phase: str = "inlet",
) -> list[FilterEntry]:
    """Filtre les entrées actives, applique la règle `toggle` et trie par `(priority, filter_id)`."""
    if phase not in TURN_FILTER_PHASES:
        raise ValueError(f"Unsupported filter phase: {phase!r}")
    enabled_set = {str(fid) for fid in (enabled_filter_ids or ())}
    selected: list[FilterEntry] = []
    for entry in filter_entries or ():
        if not entry.is_active:
            continue
        if entry.toggle and entry.filter_id not in enabled_set:
            continue
        handler = getattr(entry.instance, phase, None)
        if not callable(handler):
            continue
        selected.append(entry)
    selected.sort(key=lambda item: (int(item.priority), str(item.filter_id)))
    return selected


async def process_filter_functions(
    request: Any,
    filter_functions: Sequence[FilterEntry],
    filter_type: str,
    form_data: dict[str, Any],
    extra_params: dict[str, Any],
    *,
    enabled_filter_ids: Optional[Iterable[str]] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Exécute séquentiellement les filtres `inlet` ou `outlet` avec injection sélective."""
    pipeline = resolve_filter_pipeline(
        filter_functions,
        enabled_filter_ids=enabled_filter_ids,
        phase=filter_type,
    )
    current_data = form_data
    file_handler_used = False
    executed_filters: list[str] = []

    for entry in pipeline:
        instance = entry.instance
        _hydrate_instance_valves(instance, entry.valves)
        handler = getattr(instance, filter_type)

        base_user = _user_to_dict(extra_params.get("__user__"))
        if hasattr(instance, "UserValves"):
            base_user["valves"] = _hydrate_user_valves(instance, entry.user_valves_data)

        call_extra: dict[str, Any] = dict(extra_params)
        call_extra["__user__"] = base_user
        call_extra.setdefault("__request__", request)
        call_extra["__id__"] = entry.filter_id

        kwargs = _filter_callable_kwargs(handler, call_extra)
        result = await _maybe_await(handler(current_data, **kwargs))
        if isinstance(result, dict):
            current_data = result
        executed_filters.append(entry.filter_id)

        if filter_type == "inlet" and (entry.file_handler or bool(getattr(instance, "file_handler", False))):
            file_handler_used = True

    if filter_type == "inlet" and file_handler_used and isinstance(current_data, dict):
        current_data.pop("files", None)
        meta = current_data.get("metadata")
        if isinstance(meta, dict):
            meta.pop("files", None)

    flags: dict[str, Any] = {
        "file_handler_used": file_handler_used,
        "executed_filters": executed_filters,
    }
    return current_data, flags


def merge_model_tools_and_purge_skills(
    model_info: Optional[dict[str, Any]],
    tool_ids: list[str],
    form_data: dict[str, Any],
) -> list[str]:
    """Fusionne `model.meta.toolIds` dans `tool_ids` (ordre préservé) et purge `skill_ids`."""
    merged: list[str] = []
    seen: set[str] = set()

    def _add(tid: Any) -> None:
        clean = str(tid or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            merged.append(clean)

    for tid in tool_ids or ():
        _add(tid)

    if isinstance(model_info, dict):
        meta = model_info.get("meta") if isinstance(model_info.get("meta"), dict) else {}
        info = model_info.get("info") if isinstance(model_info.get("info"), dict) else {}
        info_meta = info.get("meta") if isinstance(info.get("meta"), dict) else {}
        for source_meta in (meta, info_meta):
            raw_ids = source_meta.get("toolIds")
            if isinstance(raw_ids, list):
                for tid in raw_ids:
                    _add(tid)

    if isinstance(form_data, dict):
        form_data.pop("skill_ids", None)
        metadata = form_data.get("metadata")
        if isinstance(metadata, dict):
            metadata.pop("skill_ids", None)

    return merged


# ---------------------------------------------------------------------------
# Bloc 5 — Exécution Pipe.pipe() & Fast-Track (F-D2-12)
# ---------------------------------------------------------------------------


def get_function_models(pipe_entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collecte les descripteurs de modèles exposés par une liste de pipes."""
    models: list[dict[str, Any]] = []
    for entry in pipe_entries or ():
        if not isinstance(entry, dict):
            continue
        pipe_id = str(entry.get("id") or "")
        pipe_name = str(entry.get("name") or pipe_id)
        instance = entry.get("instance")
        pipes_fn = getattr(instance, "pipes", None) if instance is not None else None
        if callable(pipes_fn):
            try:
                declared = pipes_fn()
                if isinstance(declared, list):
                    for sub in declared:
                        if isinstance(sub, dict) and sub.get("id"):
                            sub_id = str(sub["id"])
                            models.append(
                                {
                                    "id": f"{pipe_id}.{sub_id}" if pipe_id and "." not in sub_id else sub_id,
                                    "name": str(sub.get("name") or sub_id),
                                    "pipe": pipe_id,
                                    "owned_by": "echo",
                                }
                            )
                    continue
            except Exception as exc:
                logger.warning("Échec discovery pipes() sur %s: %s", pipe_id, exc)
        if pipe_id:
            models.append(
                {
                    "id": pipe_id,
                    "name": pipe_name,
                    "pipe": pipe_id,
                    "owned_by": "echo",
                }
            )
    return models


async def invoke_function_pipe(
    pipe_instance: Any,
    body: dict[str, Any],
    *,
    user: Optional[dict[str, Any]] = None,
    metadata: Optional[dict[str, Any]] = None,
    event_emitter: Optional[Callable[..., Any]] = None,
    event_call: Optional[Callable[..., Any]] = None,
    request: Any = None,
    tools: Optional[Any] = None,
    chat_id: Optional[str] = None,
    message_id: Optional[str] = None,
    valves: Optional[dict[str, Any]] = None,
    user_valves: Optional[dict[str, Any]] = None,
) -> AsyncIterator[Any]:
    """Hydrate Valves/UserValves, invoque `pipe_instance.pipe` et normalise le flux asynchrone."""
    _hydrate_instance_valves(pipe_instance, valves)
    user_copy = _user_to_dict(user)
    if hasattr(pipe_instance, "UserValves"):
        user_copy["valves"] = _hydrate_user_valves(pipe_instance, user_valves)
    elif user_valves is not None:
        user_copy["valves"] = dict(user_valves)

    meta_dict = dict(metadata) if isinstance(metadata, dict) else {}
    pipe_fn = getattr(pipe_instance, "pipe")
    candidate_kwargs: dict[str, Any] = {
        "__user__": user_copy,
        "__metadata__": meta_dict,
        "__event_emitter__": event_emitter,
        "__event_call__": event_call,
        "__request__": request,
        "__tools__": tools,
        "__chat_id__": chat_id,
        "__message_id__": message_id,
        "__task__": meta_dict.get("task"),
        "__task_body__": meta_dict.get("task_body"),
    }
    kwargs = _filter_callable_kwargs(pipe_fn, candidate_kwargs)
    result = pipe_fn(body, **kwargs)
    if inspect.isawaitable(result):
        result = await result

    if inspect.isasyncgen(result):
        async for chunk in result:
            yield chunk
        return
    if inspect.isgenerator(result):
        for chunk in result:
            yield chunk
        return
    if result is not None:
        yield result


async def run_fast_track_task(
    pipe_instance: Any,
    task_id: str,
    prompt_text: str,
    *,
    user: Optional[dict[str, Any]] = None,
    metadata: Optional[dict[str, Any]] = None,
    model_id: str = TURN_ORCHESTRATOR_MODEL_ID,
    request: Any = None,
) -> str:
    """Exécute une tâche auxiliaire Fast-Track (title, tags, follow_up, etc.) via `Pipe.pipe`."""
    meta = dict(metadata) if isinstance(metadata, dict) else {}
    meta["task"] = task_id
    body: dict[str, Any] = {
        "model": model_id,
        "messages": [{"role": "user", "content": str(prompt_text or "")}],
        "stream": False,
    }
    chunks: list[str] = []
    async for item in invoke_function_pipe(
        pipe_instance,
        body,
        user=user,
        metadata=meta,
        request=request,
    ):
        if isinstance(item, str):
            chunks.append(item)
        elif isinstance(item, dict):
            parsed = handle_responses_streaming_event(item)
            if parsed["content"]:
                chunks.append(parsed["content"])
    return "".join(chunks).strip()


# ---------------------------------------------------------------------------
# Bloc 6 — Tool Calling, Anti-Répétition, Permissions & Approval Gate (F-D2-13, F-D2-14)
# ---------------------------------------------------------------------------


def parse_arguments(raw_args: Any) -> dict[str, Any]:
    """Parse des arguments d'outil JSON/dict sans lever sur payload malformé."""
    if isinstance(raw_args, dict):
        return dict(raw_args)
    parsed = _safe_json_loads(raw_args, default={})
    return dict(parsed) if isinstance(parsed, dict) else {}


def normalize_arguments(args: dict[str, Any]) -> dict[str, Any]:
    """Normalise récursivement un dictionnaire d'arguments (clés triées)."""
    if not isinstance(args, dict):
        return {}
    normalized: dict[str, Any] = {}
    for key in sorted(args.keys()):
        val = args[key]
        if isinstance(val, dict):
            normalized[str(key)] = normalize_arguments(val)
        elif isinstance(val, list):
            normalized[str(key)] = [
                normalize_arguments(item) if isinstance(item, dict) else item
                for item in val
            ]
        else:
            normalized[str(key)] = val
    return normalized


def prepare_tool_call(tool_call: dict[str, Any]) -> dict[str, Any]:
    """Normalise un appel d'outil en préservant `status='completed'` (invariant BLQ-13)."""
    raw = dict(tool_call or {})
    fn_obj = raw.get("function") if isinstance(raw.get("function"), dict) else {}
    call_id = str(raw.get("id") or raw.get("call_id") or f"call_{uuid.uuid4().hex[:12]}")
    name = str(fn_obj.get("name") or raw.get("name") or "").strip()
    raw_args = fn_obj.get("arguments") if "arguments" in fn_obj else raw.get("arguments")
    parsed_args = normalize_arguments(parse_arguments(raw_args))

    # Invariant BLQ-13 : lorsque les arguments sont déjà scellés (chaîne JSON non vide
    # ou dict présent), le statut `completed` est préservé afin d'éviter un blocage UI.
    existing_status = str(raw.get("status") or "").strip()
    args_sealed = isinstance(raw_args, dict) or (
        isinstance(raw_args, str) and raw_args.strip() != ""
    )
    if existing_status == TURN_TOOL_STATUS_COMPLETED or (not existing_status and args_sealed):
        status = TURN_TOOL_STATUS_COMPLETED
    else:
        status = existing_status or TURN_TOOL_STATUS_INCOMPLETE

    return {
        "id": call_id,
        "call_id": call_id,
        "type": "function",
        "name": name,
        "arguments": parsed_args,
        "function": {
            "name": name,
            "arguments": json.dumps(parsed_args, ensure_ascii=False),
        },
        "status": status,
    }


def _tool_signature(tool_name: str, normalized_args: dict[str, Any]) -> str:
    return f"{tool_name}:{json.dumps(normalized_args, sort_keys=True, ensure_ascii=False)}"


def tool_repetition_error(
    tool_name: str,
    normalized_args: dict[str, Any],
    failure_history: dict[str, int],
    *,
    max_repetitions: int = TURN_MAX_TOOL_REPETITIONS,
) -> Optional[str]:
    """Détecte et bloque la répétition d'un appel identique après `max_repetitions` échecs."""
    sig = _tool_signature(tool_name, normalized_args)
    count = int(failure_history.get(sig, 0))
    if count >= max(1, int(max_repetitions)):
        return (
            f"Appel répété bloqué pour '{tool_name}' après {count} échecs consécutifs identiques."
        )
    return None


def split_tool_calls(
    tool_calls: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Sépare les appels prêts à exécuter des appels incomplets/invalides."""
    ready: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    for raw in tool_calls or ():
        prepared = prepare_tool_call(raw)
        if prepared["name"] and prepared["status"] == TURN_TOOL_STATUS_COMPLETED:
            ready.append(prepared)
        else:
            incomplete.append(prepared)
    return ready, incomplete


def recover_tool_calls(raw_text: str) -> list[dict[str, Any]]:
    """Extrait des appels d'outils structurés depuis un texte XML `<tool_call>` ou bloc JSON."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return []
    recovered: list[dict[str, Any]] = []
    matches = list(TURN_RECOVER_TOOL_XML_RE.findall(raw_text))
    if not matches:
        matches = list(TURN_RECOVER_TOOL_FENCE_RE.findall(raw_text))
    for blob in matches:
        parsed = _safe_json_loads(blob)
        if not isinstance(parsed, dict) or not parsed.get("name"):
            continue
        recovered.append(
            prepare_tool_call(
                {
                    "id": parsed.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    "name": str(parsed["name"]),
                    "arguments": parsed.get("arguments") or parsed.get("parameters") or {},
                    "status": TURN_TOOL_STATUS_COMPLETED,
                }
            )
        )
    return recovered


def final_answer_payload(
    content: str,
    *,
    output: Optional[list[dict[str, Any]]] = None,
    finish_reason: str = TURN_FINISH_REASON_STOP,
) -> dict[str, Any]:
    return {
        "content": str(content or ""),
        "output": copy.deepcopy(output) if output is not None else [],
        "finish_reason": finish_reason,
    }


def resolve_tool_approval_mode(
    user: Optional[dict[str, Any]] = None,
    metadata: Optional[dict[str, Any]] = None,
    model_info: Optional[dict[str, Any]] = None,
    default_mode: str = "full",
) -> str:
    """Résout le mode d'approbation (`full` | `ask` | `auto`) par priorité décroissante."""
    candidates: list[Any] = []
    if isinstance(metadata, dict):
        candidates.append(metadata.get("tool_approval_mode"))
    if isinstance(user, dict):
        settings = user.get("settings") if isinstance(user.get("settings"), dict) else {}
        ui = settings.get("ui") if isinstance(settings.get("ui"), dict) else {}
        candidates.append(ui.get("toolApprovalMode") or settings.get("tool_approval_mode"))
    if isinstance(model_info, dict):
        meta = model_info.get("meta") if isinstance(model_info.get("meta"), dict) else {}
        candidates.append(meta.get("tool_approval_mode"))
    candidates.append(default_mode)
    for raw in candidates:
        mode = str(raw or "").strip().lower()
        if mode in TURN_TOOL_APPROVAL_MODES:
            return mode
    return "full"


def tool_permission_fingerprint(tool_name: str, arguments: dict[str, Any]) -> str:
    """Empreinte SHA-256 déterministe d'une autorisation `(tool_name, arguments)`."""
    canonical = json.dumps(
        {"name": str(tool_name or ""), "arguments": normalize_arguments(arguments)},
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def requires_tool_approval(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    approval_mode: str = "full",
    approved_fingerprints: Optional[set[str]] = None,
    auto_requires_approval_fn: Optional[Callable[[str, dict[str, Any]], bool]] = None,
    is_saved_chat: bool = True,
) -> bool:
    """Détermine si un appel d'outil doit être mis en pause pour validation utilisateur."""
    mode = str(approval_mode or "full").strip().lower()
    if mode == "full" or not is_saved_chat:
        return False
    fp = tool_permission_fingerprint(tool_name, arguments)
    if approved_fingerprints and fp in approved_fingerprints:
        return False
    if mode == "ask":
        return True
    if mode == "auto":
        if callable(auto_requires_approval_fn):
            return bool(auto_requires_approval_fn(tool_name, arguments))
        return not str(tool_name or "").strip().lower().startswith(TURN_AUTO_READONLY_PREFIXES)
    return False


class ResolveToolCallForm(BaseModel):
    """Payload de résolution utilisateur d'un appel d'outil en attente (Approval Gate)."""

    tool_call_id: str
    action: Literal["approve", "reject", "answer"]
    answer: Optional[str] = None
    reason: Optional[str] = None
    remember: bool = False


def pending_tool_calls(output_items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retourne les items `function_call` en attente d'approbation."""
    return [
        item
        for item in (output_items or ())
        if isinstance(item, dict)
        and item.get("type") == "function_call"
        and item.get("status") in {TURN_TOOL_STATUS_PENDING, TURN_TOOL_STATUS_REQUIRES_APPROVAL}
    ]


def complete_tool_call(
    output_items: list[dict[str, Any]],
    tool_call_id: str,
    output_value: Any,
    *,
    status: str = TURN_TOOL_STATUS_COMPLETED,
) -> list[dict[str, Any]]:
    """Met à jour le statut d'un appel et insère/remplace son `function_call_output`."""
    items = [copy.deepcopy(it) for it in (output_items or ()) if isinstance(it, dict)]
    target_id = str(tool_call_id or "")
    for item in items:
        cid = str(item.get("call_id") or item.get("id") or "")
        if item.get("type") == "function_call" and cid == target_id:
            item["status"] = status
    serialized = (
        output_value
        if isinstance(output_value, str)
        else json.dumps(output_value, ensure_ascii=False)
    )
    output_idx: Optional[int] = None
    for idx, item in enumerate(items):
        cid = str(item.get("call_id") or item.get("tool_call_id") or "")
        if item.get("type") == "function_call_output" and cid == target_id:
            output_idx = idx
            break
    out_entry: dict[str, Any] = {
        "type": "function_call_output",
        "call_id": target_id,
        "output": serialized,
        "status": status,
    }
    if output_idx is not None:
        items[output_idx] = out_entry
    else:
        items.append(out_entry)
    return items


def resolve_tool_call_output(
    output_items: list[dict[str, Any]],
    form: ResolveToolCallForm,
) -> dict[str, Any]:
    """Applique une décision utilisateur (`approve` | `reject` | `answer`) sur `output_items`."""
    items = [copy.deepcopy(it) for it in (output_items or ()) if isinstance(it, dict)]
    target_id = str(form.tool_call_id)
    matched_call: Optional[dict[str, Any]] = None
    for item in items:
        cid = str(item.get("call_id") or item.get("id") or "")
        if item.get("type") == "function_call" and cid == target_id:
            matched_call = item
            break

    if form.action == "approve":
        if matched_call is not None:
            matched_call["status"] = TURN_TOOL_STATUS_COMPLETED
        return {
            "status": "approved",
            "tool_call_id": target_id,
            "action": form.action,
            "output_items": items,
            "should_execute": matched_call is not None,
            "resume_payload": {
                "tool_call": copy.deepcopy(matched_call) if matched_call else None,
                "remember": bool(form.remember),
            },
        }
    if form.action == "reject":
        reason_text = str(form.reason or "Appel d'outil rejeté par l'utilisateur.")
        updated = complete_tool_call(
            items,
            target_id,
            reason_text,
            status=TURN_TOOL_STATUS_REJECTED,
        )
        return {
            "status": TURN_TOOL_STATUS_REJECTED,
            "tool_call_id": target_id,
            "action": form.action,
            "output_items": updated,
            "should_execute": False,
            "resume_payload": {"tool_call_id": target_id, "reason": reason_text},
        }
    answer_text = str(form.answer if form.answer is not None else "")
    updated = complete_tool_call(
        items,
        target_id,
        answer_text,
        status=TURN_TOOL_STATUS_COMPLETED,
    )
    return {
        "status": "answered",
        "tool_call_id": target_id,
        "action": form.action,
        "output_items": updated,
        "should_execute": False,
        "resume_payload": {"tool_call_id": target_id, "answer": answer_text},
    }


def build_tool_approval_resume_payload(
    chat_id: str,
    assistant_message_id: str,
    resolved: dict[str, Any],
) -> dict[str, Any]:
    """Construit le payload structuré de reprise de tour après Approval Gate."""
    return {
        "chat_id": str(chat_id or ""),
        "message_id": str(assistant_message_id or ""),
        "tool_call_id": resolved.get("tool_call_id"),
        "action": resolved.get("action"),
        "should_execute": bool(resolved.get("should_execute")),
        "output_items": copy.deepcopy(resolved.get("output_items") or []),
        "resume_payload": copy.deepcopy(resolved.get("resume_payload") or {}),
    }


async def pause_for_tool_approval(
    *,
    user_id: str,
    chat_id: str,
    message_id: str,
    pending_calls: list[dict[str, Any]],
    output_items: list[dict[str, Any]],
    wm: Any = None,
    persist_fn: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """Met un tour en pause Approval Gate (`done=False`, `pending_approval=True`)."""
    pending_ids = {str(c.get("id") or c.get("call_id") or "") for c in pending_calls}
    items = [copy.deepcopy(it) for it in output_items if isinstance(it, dict)]
    for item in items:
        cid = str(item.get("call_id") or item.get("id") or "")
        if item.get("type") == "function_call" and cid in pending_ids:
            item["status"] = TURN_TOOL_STATUS_PENDING
    if callable(persist_fn):
        await _maybe_await(
            persist_fn(
                {
                    "done": False,
                    "pending_approval": True,
                    "output": items,
                }
            )
        )
    manager = wm if wm is not None else get_window_manager()
    if manager is not None and user_id and chat_id:
        await manager.emit_chat_active(
            user_id,
            chat_id,
            active=True,
            pending_approval=True,
            message_id=message_id or None,
        )
    return {
        "paused": True,
        "pending_calls": copy.deepcopy(pending_calls),
        "output_items": items,
    }


async def _invoke_single_tool(
    tool_call: dict[str, Any],
    tools_map: dict[str, dict[str, Any]],
    *,
    events: Optional[EchoEvents] = None,
) -> dict[str, Any]:
    """Exécute un outil unique en préservant `status='completed'` pendant l'exécution."""
    call_id = str(tool_call.get("id") or tool_call.get("call_id") or "")
    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("arguments") if isinstance(tool_call.get("arguments"), dict) else {}
    tool_entry = tools_map.get(tool_name)
    if tool_entry is None:
        return {
            "id": call_id,
            "name": tool_name,
            "arguments": args,
            "status": TURN_TOOL_STATUS_FAILED,
            "ok": False,
            "result": f"Outil introuvable : '{tool_name}'.",
        }
    callable_fn = tool_entry.get("callable") if isinstance(tool_entry, dict) else tool_entry
    if not callable(callable_fn):
        return {
            "id": call_id,
            "name": tool_name,
            "arguments": args,
            "status": TURN_TOOL_STATUS_FAILED,
            "ok": False,
            "result": f"Outil non appelable : '{tool_name}'.",
        }
    if events is not None:
        await events.running(f"Exécution outil : {tool_name}")
    try:
        raw_result = await _maybe_await(callable_fn(**args))
        return {
            "id": call_id,
            "name": tool_name,
            "arguments": args,
            "status": TURN_TOOL_STATUS_COMPLETED,
            "ok": True,
            "result": raw_result,
        }
    except Exception as exc:
        logger.warning("Erreur exécution outil %s (%s): %s", tool_name, call_id, exc)
        return {
            "id": call_id,
            "name": tool_name,
            "arguments": args,
            "status": TURN_TOOL_STATUS_FAILED,
            "ok": False,
            "result": f"Erreur outil '{tool_name}': {exc}",
        }


async def execute_tool_calls_batch(
    tool_calls: Sequence[dict[str, Any]],
    tools_map: dict[str, dict[str, Any]],
    *,
    events: Optional[EchoEvents] = None,
    max_parallel: int = ECHO_MAX_PARALLEL_TOOLS_PER_TURN,
    approval_mode: str = "full",
    approved_fingerprints: Optional[set[str]] = None,
    auto_requires_approval_fn: Optional[Callable[[str, dict[str, Any]], bool]] = None,
    is_saved_chat: bool = True,
    failure_history: Optional[dict[str, int]] = None,
    user_id: str = "",
    chat_id: str = "",
    message_id: str = "",
    wm: Any = None,
    persist_fn: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """Exécute un lot d'outils en deux phases : Phase A séquentielle puis Phase B Semaphore(5).

    Phase A : normalisation (`status='completed'` préservé sur arguments scellés),
    contrôle anti-répétition (2 échecs consécutifs) et Approval Gate.
    Phase B : exécution parallèle bornée par `asyncio.Semaphore(max_parallel)` avec
    `await events.clear_running()` garanti en `finally`.
    """
    hist = failure_history if failure_history is not None else {}
    ready_calls: list[dict[str, Any]] = []
    pending_calls: list[dict[str, Any]] = []
    blocked_results: list[dict[str, Any]] = []
    output_items: list[dict[str, Any]] = []

    try:
        # Phase A — Validation séquentielle, anti-répétition & Approval Gate
        for raw in tool_calls or ():
            prepared = prepare_tool_call(raw)
            call_item = {
                "type": "function_call",
                "id": prepared["id"],
                "call_id": prepared["id"],
                "name": prepared["name"],
                "arguments": json.dumps(prepared["arguments"], ensure_ascii=False),
                "status": prepared["status"],
            }
            output_items.append(call_item)

            rep_err = tool_repetition_error(prepared["name"], prepared["arguments"], hist)
            if rep_err is not None:
                blocked_results.append(
                    {
                        "id": prepared["id"],
                        "name": prepared["name"],
                        "arguments": prepared["arguments"],
                        "status": TURN_TOOL_STATUS_FAILED,
                        "ok": False,
                        "result": rep_err,
                    }
                )
                output_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": prepared["id"],
                        "output": rep_err,
                        "status": TURN_TOOL_STATUS_FAILED,
                    }
                )
                continue

            if requires_tool_approval(
                prepared["name"],
                prepared["arguments"],
                approval_mode=approval_mode,
                approved_fingerprints=approved_fingerprints,
                auto_requires_approval_fn=auto_requires_approval_fn,
                is_saved_chat=is_saved_chat,
            ):
                prepared["status"] = TURN_TOOL_STATUS_PENDING
                call_item["status"] = TURN_TOOL_STATUS_PENDING
                pending_calls.append(prepared)
                continue

            ready_calls.append(prepared)

        if pending_calls:
            pause_info = await pause_for_tool_approval(
                user_id=user_id,
                chat_id=chat_id,
                message_id=message_id,
                pending_calls=pending_calls,
                output_items=output_items,
                wm=wm,
                persist_fn=persist_fn,
            )
            return {
                "paused": True,
                "pending_calls": pause_info["pending_calls"],
                "results": blocked_results,
                "output_items": pause_info["output_items"],
            }

        # Phase B — Exécution parallèle bornée par Semaphore(max_parallel)
        semaphore = asyncio.Semaphore(max(TURN_MIN_PARALLEL_TOOLS, int(max_parallel)))

        async def _guarded_exec(tc: dict[str, Any]) -> dict[str, Any]:
            # Invariant BLQ-13 : le tool_call reste marqué `completed` pendant son exécution.
            tc["status"] = TURN_TOOL_STATUS_COMPLETED
            async with semaphore:
                return await _invoke_single_tool(tc, tools_map, events=events)

        gathered = await asyncio.gather(
            *(_guarded_exec(tc) for tc in ready_calls),
            return_exceptions=True,
        )

        results = list(blocked_results)
        for tc, outcome in zip(ready_calls, gathered):
            if isinstance(outcome, BaseException):
                res_obj = {
                    "id": tc["id"],
                    "name": tc["name"],
                    "arguments": tc["arguments"],
                    "status": TURN_TOOL_STATUS_FAILED,
                    "ok": False,
                    "result": f"Erreur outil '{tc['name']}': {outcome}",
                }
            else:
                res_obj = outcome
            sig = _tool_signature(tc["name"], tc["arguments"])
            if res_obj.get("ok"):
                hist.pop(sig, None)
            else:
                hist[sig] = int(hist.get(sig, 0)) + 1
            results.append(res_obj)
            raw_out = res_obj.get("result")
            out_str = (
                raw_out
                if isinstance(raw_out, str)
                else json.dumps(raw_out, ensure_ascii=False)
            )
            output_items.append(
                {
                    "type": "function_call_output",
                    "call_id": tc["id"],
                    "output": out_str,
                    "status": res_obj.get("status", TURN_TOOL_STATUS_COMPLETED),
                }
            )

        return {
            "paused": False,
            "pending_calls": [],
            "results": results,
            "output_items": output_items,
        }
    finally:
        if events is not None:
            await events.clear_running()


async def resume_tool_calls(
    resolved_payload: dict[str, Any],
    tools_map: dict[str, dict[str, Any]],
    *,
    events: Optional[EchoEvents] = None,
    max_parallel: int = ECHO_MAX_PARALLEL_TOOLS_PER_TURN,
    user_id: str = "",
    chat_id: str = "",
    message_id: str = "",
) -> dict[str, Any]:
    """Reprend l'exécution des appels d'outils approuvés après Approval Gate."""
    del user_id, chat_id, message_id
    output_items = copy.deepcopy(resolved_payload.get("output_items") or [])
    inner = resolved_payload.get("resume_payload") if isinstance(resolved_payload.get("resume_payload"), dict) else {}
    pending_list: list[dict[str, Any]] = []
    if isinstance(inner.get("tool_call"), dict):
        pending_list.append(inner["tool_call"])
    elif isinstance(resolved_payload.get("tool_calls"), list):
        pending_list.extend(resolved_payload["tool_calls"])

    if not pending_list or not resolved_payload.get("should_execute", True):
        if events is not None:
            await events.clear_running()
        return {"paused": False, "results": [], "output_items": output_items}

    semaphore = asyncio.Semaphore(max(TURN_MIN_PARALLEL_TOOLS, int(max_parallel)))

    try:
        async def _guarded(tc: dict[str, Any]) -> dict[str, Any]:
            prepared = prepare_tool_call(tc)
            prepared["status"] = TURN_TOOL_STATUS_COMPLETED
            async with semaphore:
                return await _invoke_single_tool(prepared, tools_map, events=events)

        gathered = await asyncio.gather(
            *(_guarded(tc) for tc in pending_list),
            return_exceptions=True,
        )
        results: list[dict[str, Any]] = []
        for tc, outcome in zip(pending_list, gathered):
            tc_id = str(tc.get("id") or tc.get("call_id") or "")
            if isinstance(outcome, BaseException):
                res_obj = {
                    "id": tc_id,
                    "name": str(tc.get("name") or ""),
                    "status": TURN_TOOL_STATUS_FAILED,
                    "ok": False,
                    "result": str(outcome),
                }
            else:
                res_obj = outcome
            results.append(res_obj)
            output_items = complete_tool_call(
                output_items,
                tc_id,
                res_obj.get("result"),
                status=str(res_obj.get("status") or TURN_TOOL_STATUS_COMPLETED),
            )
        return {"paused": False, "results": results, "output_items": output_items}
    finally:
        if events is not None:
            await events.clear_running()


# ---------------------------------------------------------------------------
# Bloc 7 — Post-Traitement Résultats, Images Base64, SSRF & Embeds (F-D2-15)
# ---------------------------------------------------------------------------


def get_image_url_from_base64(
    data_uri: str,
    *,
    user_id: str = "",
    chat_id: str = "",
    save_callback: Optional[Callable[[bytes, str, str], str]] = None,
) -> Optional[str]:
    """Décode une image data-URI base64 et la persiste via `save_callback` si fourni."""
    del user_id, chat_id
    decoded = _decode_data_uri(data_uri)
    if decoded is None:
        return None
    raw_bytes, mime, ext = decoded
    if not mime.startswith("image/"):
        return None
    filename = f"image_{uuid.uuid4().hex[:12]}.{ext or TURN_DEFAULT_IMAGE_EXTENSION}"
    if callable(save_callback):
        return str(save_callback(raw_bytes, filename, mime))
    return data_uri.strip()


def get_file_url_from_base64(
    data_uri: str,
    *,
    filename: str = "file.bin",
    user_id: str = "",
    chat_id: str = "",
    save_callback: Optional[Callable[[bytes, str, str], str]] = None,
) -> Optional[str]:
    """Décode un fichier data-URI base64 et le persiste via `save_callback` si fourni."""
    del user_id, chat_id
    decoded = _decode_data_uri(data_uri)
    if decoded is None:
        return None
    raw_bytes, mime, ext = decoded
    target_name = str(filename or "").strip() or f"file_{uuid.uuid4().hex[:12]}.{ext}"
    if callable(save_callback):
        return str(save_callback(raw_bytes, target_name, mime or TURN_DEFAULT_CONTENT_TYPE))
    return data_uri.strip()


def convert_markdown_base64_images(
    markdown_text: str,
    *,
    user_id: str = "",
    chat_id: str = "",
    save_callback: Optional[Callable[[bytes, str, str], str]] = None,
) -> str:
    """Remplace les images Markdown inline base64 par les URL retournées par `save_callback`."""
    if not isinstance(markdown_text, str) or TURN_IMAGE_DATA_URI_PREFIX not in markdown_text:
        return str(markdown_text or "")

    def _replace(match: re.Match[str]) -> str:
        alt = match.group("alt")
        uri = match.group("uri")
        resolved = get_image_url_from_base64(
            uri,
            user_id=user_id,
            chat_id=chat_id,
            save_callback=save_callback,
        )
        return f"![{alt}]({resolved})" if resolved else match.group(0)

    return TURN_MARKDOWN_BASE64_IMG_RE.sub(_replace, markdown_text)


def validate_remote_file_url(
    url: str,
    *,
    allow_local: Optional[bool] = None,
    filter_list: Optional[Sequence[str]] = None,
) -> bool:
    """Valide une URL distante via la garde anti-SSRF SSOT `echo_net_safety.validate_url`."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        return bool(validate_url(url.strip(), allow_local=allow_local, filter_list=filter_list))
    except Exception:
        return False


def externalize_embed_html(
    user_id: str,
    chat_id: str,
    html: str,
    *,
    min_chars: int = TURN_EMBED_EXTERNALIZE_MIN_CHARS,
) -> str:
    """Externalise un embed HTML volumineux sous `echo-embed://...` via `echo_paths`."""
    content = str(html or "")
    if content.startswith(EMBED_URI_PREFIX):
        return content
    if len(content) < max(0, int(min_chars)):
        return content
    return save_embed_html_document(user_id, chat_id, content)


def process_tool_result(
    raw_result: Any,
    *,
    user_id: str = "",
    chat_id: str = "",
    tool_name: str = "",
    save_callback: Optional[Callable[[bytes, str, str], str]] = None,
    externalize_min_chars: int = TURN_EMBED_EXTERNALIZE_MIN_CHARS,
) -> dict[str, Any]:
    """Post-traite le résultat d'un outil (images base64, validation SSRF, embeds HTML)."""
    del tool_name
    files: list[dict[str, Any]] = []
    embeds: list[str] = []
    citations: list[dict[str, Any]] = []
    content_text = ""

    if isinstance(raw_result, dict):
        if isinstance(raw_result.get("content"), str):
            content_text = raw_result["content"]
        elif "result" in raw_result and isinstance(raw_result["result"], str):
            content_text = raw_result["result"]
        else:
            content_text = json.dumps(raw_result, ensure_ascii=False)

        for entry in raw_result.get("files") or ():
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            url = str(item.get("url") or "").strip()
            if url.lower().startswith(TURN_HTTP_URL_PREFIXES):
                if not validate_remote_file_url(url):
                    continue
            elif url.startswith("data:"):
                saved_url = (
                    get_image_url_from_base64(
                        url,
                        user_id=user_id,
                        chat_id=chat_id,
                        save_callback=save_callback,
                    )
                    if url.startswith(TURN_IMAGE_DATA_URI_PREFIX)
                    else get_file_url_from_base64(
                        url,
                        filename=str(item.get("name") or "file.bin"),
                        user_id=user_id,
                        chat_id=chat_id,
                        save_callback=save_callback,
                    )
                )
                if saved_url:
                    item["url"] = saved_url
            files.append(item)

        for raw_embed in raw_result.get("embeds") or ():
            embed_str = str(raw_embed or "")
            if not embed_str:
                continue
            if TURN_EMBED_HTML_RE.search(embed_str) or len(embed_str) >= externalize_min_chars:
                embed_str = externalize_embed_html(
                    user_id,
                    chat_id,
                    embed_str,
                    min_chars=externalize_min_chars,
                )
            embeds.append(embed_str)

        for cit in raw_result.get("citations") or ():
            if isinstance(cit, dict):
                citations.append(dict(cit))
    elif isinstance(raw_result, str):
        content_text = raw_result
    elif raw_result is None:
        content_text = ""
    else:
        content_text = json.dumps(raw_result, ensure_ascii=False)

    content_text = convert_markdown_base64_images(
        content_text,
        user_id=user_id,
        chat_id=chat_id,
        save_callback=save_callback,
    )
    if TURN_EMBED_HTML_RE.search(content_text) and len(content_text) >= externalize_min_chars:
        embeds.append(
            externalize_embed_html(
                user_id,
                chat_id,
                content_text,
                min_chars=externalize_min_chars,
            )
        )

    return {
        "content": content_text,
        "files": files,
        "embeds": embeds,
        "citations": citations,
    }


# ---------------------------------------------------------------------------
# Bloc 8 — Streaming, DeltaAccumulator, Erreurs BLQ-13 & SSE OpenAI (F-D2-13, F-D2-25)
# ---------------------------------------------------------------------------


def get_response_delta_key(chunk: dict[str, Any]) -> Optional[str]:
    """Identifie la clé de delta portée par un chunk OpenAI ou interne."""
    if not isinstance(chunk, dict):
        return None
    if "content" in chunk:
        return "content"
    if "reasoning_content" in chunk:
        return "reasoning_content"
    if "tool_calls" in chunk:
        return "tool_calls"
    choices = chunk.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        delta = choices[0].get("delta")
        if isinstance(delta, dict):
            for key in ("content", "reasoning_content", "tool_calls"):
                if key in delta:
                    return key
    return None


def handle_responses_streaming_event(chunk: Any) -> dict[str, Any]:
    """Normalise un chunk de streaming brut vers un dictionnaire canonique."""
    normalized: dict[str, Any] = {
        "content": "",
        "reasoning_content": "",
        "tool_calls": [],
        "finish_reason": None,
        "usage": None,
        "error": None,
        "response_metadata": None,
    }
    if isinstance(chunk, str):
        normalized["content"] = chunk
        return normalized
    if not isinstance(chunk, dict):
        return normalized

    if "error" in chunk and chunk["error"]:
        normalized["error"] = chunk["error"]
    if isinstance(chunk.get("usage"), dict):
        normalized["usage"] = dict(chunk["usage"])
    if isinstance(chunk.get("response_metadata"), dict):
        normalized["response_metadata"] = dict(chunk["response_metadata"])

    choices = chunk.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        first = choices[0]
        if first.get("finish_reason") is not None:
            normalized["finish_reason"] = str(first["finish_reason"])
        delta = first.get("delta") if isinstance(first.get("delta"), dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        source = delta or message
        if isinstance(source.get("content"), str):
            normalized["content"] = source["content"]
        if isinstance(source.get("reasoning_content"), str):
            normalized["reasoning_content"] = source["reasoning_content"]
        if isinstance(source.get("tool_calls"), list):
            normalized["tool_calls"] = copy.deepcopy(source["tool_calls"])
        return normalized

    if isinstance(chunk.get("content"), str):
        normalized["content"] = chunk["content"]
    if isinstance(chunk.get("reasoning_content"), str):
        normalized["reasoning_content"] = chunk["reasoning_content"]
    if isinstance(chunk.get("tool_calls"), list):
        normalized["tool_calls"] = copy.deepcopy(chunk["tool_calls"])
    if chunk.get("finish_reason") is not None:
        normalized["finish_reason"] = str(chunk["finish_reason"])
    return normalized


def detect_provider_stream_error(
    chunk: Any,
    response_metadata: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Détecte une erreur fournisseur dans le chunk ou ses métadonnées (invariant BLQ-13)."""
    if isinstance(chunk, dict):
        raw_err = chunk.get("error")
        if raw_err:
            return _extract_error_message(raw_err)
        choices = chunk.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            if str(choices[0].get("finish_reason") or "") == TURN_FINISH_REASON_ERROR:
                return _extract_error_message(choices[0].get("error")) or "Provider stream error"
        if str(chunk.get("finish_reason") or "") == TURN_FINISH_REASON_ERROR:
            return _extract_error_message(chunk.get("error")) or "Provider stream error"
        meta = chunk.get("response_metadata")
        if isinstance(meta, dict) and meta.get("error"):
            return _extract_error_message(meta.get("error"))
    if isinstance(response_metadata, dict) and response_metadata.get("error"):
        return _extract_error_message(response_metadata.get("error"))
    return None


class DeltaAccumulator:
    """Tampon de streaming à flush borné (`150ms` ou `256` caractères)."""

    def __init__(
        self,
        *,
        user_id: str,
        chat_id: str,
        message_id: str,
        task_id: str = "",
        wm: Any = None,
        registry: Optional[EchoTurnRegistry] = None,
        flush_interval_sec: float = TURN_DELTA_FLUSH_INTERVAL_SEC,
        char_threshold: int = TURN_DELTA_FLUSH_CHAR_THRESHOLD,
        target_client_id: str = "",
    ) -> None:
        self.user_id = user_id
        self.chat_id = chat_id
        self.message_id = message_id
        self.task_id = task_id
        self.wm = wm
        self.registry = registry
        self.flush_interval_sec = float(flush_interval_sec)
        self.char_threshold = int(char_threshold)
        self.target_client_id = target_client_id
        self._pending_text: list[str] = []
        self._pending_reasoning: list[str] = []
        self._pending_output: list[dict[str, Any]] = []
        self._last_flush_mono: float = time.monotonic()
        self.accumulated_text: str = ""
        self.accumulated_reasoning: str = ""

    def queue_pending_delta_data(
        self,
        delta_text: str = "",
        reasoning: str = "",
        output_item: Optional[dict[str, Any]] = None,
    ) -> None:
        if delta_text:
            self._pending_text.append(delta_text)
            self.accumulated_text += delta_text
        if reasoning:
            self._pending_reasoning.append(reasoning)
            self.accumulated_reasoning += reasoning
        if isinstance(output_item, dict):
            self._pending_output.append(copy.deepcopy(output_item))

    def _pending_len(self) -> int:
        return sum(len(s) for s in self._pending_text) + sum(len(s) for s in self._pending_reasoning)

    async def flush_pending_delta_data(self, threshold: int = 0) -> bool:
        """Émet les deltas accumulés vers EchoTurnRegistry et EchoWindowManager.

        Lorsque `threshold > 0`, n'émet que si la taille accumulée atteint le seuil
        ou si `flush_interval_sec` s'est écoulé depuis le dernier flush.
        """
        pending_len = self._pending_len()
        has_output = bool(self._pending_output)
        if pending_len == 0 and not has_output:
            return False
        now_mono = time.monotonic()
        if threshold > 0 and not has_output:
            elapsed = now_mono - self._last_flush_mono
            if pending_len < threshold and elapsed < self.flush_interval_sec:
                return False

        text_chunk = "".join(self._pending_text)
        output_chunk = list(self._pending_output)
        self._pending_text.clear()
        self._pending_reasoning.clear()
        self._pending_output.clear()
        self._last_flush_mono = now_mono

        if self.registry is not None and self.task_id:
            self.registry.append_live_delta(
                self.task_id,
                self.chat_id,
                self.message_id,
                text_chunk,
                output_items=output_chunk or None,
            )
        if self.wm is not None and self.user_id and self.chat_id:
            await self.wm.emit_turn_delta(
                self.user_id,
                self.chat_id,
                self.message_id,
                delta_kind="text" if text_chunk else "output",
                content=text_chunk or None,
                output=output_chunk or None,
                done=False,
                target_client_id=self.target_client_id,
            )
        return True


def format_openai_sse_chunk(
    chunk_id: str,
    model: str,
    *,
    content: Optional[str] = None,
    reasoning_content: Optional[str] = None,
    tool_calls: Optional[list[dict[str, Any]]] = None,
    finish_reason: Optional[str] = None,
    usage: Optional[dict[str, Any]] = None,
    created: Optional[int] = None,
) -> str:
    """Formate une trame SSE OpenAI `data: {...}\\n\\n`."""
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    if reasoning_content is not None:
        delta["reasoning_content"] = reasoning_content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    payload: dict[str, Any] = {
        "id": str(chunk_id),
        "object": "chat.completion.chunk",
        "created": int(created if created is not None else time.time()),
        "model": str(model),
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        payload["usage"] = usage
    return f"{TURN_SSE_DATA_PREFIX}{json.dumps(payload, ensure_ascii=False)}{TURN_SSE_FRAME_SUFFIX}"


def format_openai_sse_done() -> str:
    return TURN_SSE_DONE_FRAME


async def stream_openai_sse_chunks(
    raw_stream: AsyncIterator[Any],
    *,
    model: str,
    completion_id: Optional[str] = None,
) -> AsyncIterator[str]:
    """Transforme un flux brut en trames SSE OpenAI terminées par `data: [DONE]\\n\\n`."""
    cid = str(completion_id or f"{TURN_DEFAULT_FALLBACK_COMPLETION_PREFIX}{uuid.uuid4().hex[:16]}")
    last_finish: Optional[str] = None
    last_usage: Optional[dict[str, Any]] = None

    async for raw_item in raw_stream:
        parsed = handle_responses_streaming_event(raw_item)
        if parsed["error"]:
            yield format_openai_sse_chunk(
                cid,
                model,
                content=f"[ERROR] {_extract_error_message(parsed['error'])}",
                finish_reason=TURN_FINISH_REASON_FAILED,
            )
            yield format_openai_sse_done()
            return
        if parsed["usage"] is not None:
            last_usage = parsed["usage"]
        if parsed["finish_reason"] is not None:
            last_finish = parsed["finish_reason"]
        if parsed["content"] or parsed["reasoning_content"] or parsed["tool_calls"]:
            yield format_openai_sse_chunk(
                cid,
                model,
                content=parsed["content"] or None,
                reasoning_content=parsed["reasoning_content"] or None,
                tool_calls=parsed["tool_calls"] or None,
            )

    yield format_openai_sse_chunk(
        cid,
        model,
        finish_reason=last_finish or TURN_FINISH_REASON_STOP,
        usage=last_usage,
    )
    yield format_openai_sse_done()


def build_openai_completion_response(
    content: str,
    *,
    model: str,
    completion_id: Optional[str] = None,
    usage: Optional[dict[str, Any]] = None,
    finish_reason: str = TURN_FINISH_REASON_STOP,
    echo_meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Construit une réponse OpenAI `chat.completion` alignée sur `EchoEvalBridge`."""
    cid = str(completion_id or f"{TURN_DEFAULT_FALLBACK_COMPLETION_PREFIX}{uuid.uuid4().hex[:16]}")
    raw_usage = usage if isinstance(usage, dict) else {}
    norm_usage: dict[str, int] = {
        "input_tokens": int(raw_usage.get("input_tokens") or raw_usage.get("prompt_tokens") or 0),
        "output_tokens": int(raw_usage.get("output_tokens") or raw_usage.get("completion_tokens") or 0),
    }
    resp = format_openai_chat_completion(
        cid,
        model,
        str(content or ""),
        (),
        norm_usage,
        echo_meta=dict(echo_meta or {}),
    )
    if resp.get("choices") and isinstance(resp["choices"][0], dict):
        resp["choices"][0]["finish_reason"] = finish_reason
    return resp


# ---------------------------------------------------------------------------
# Bloc 9 — Orchestration Complète du Tour (F-D2-09, F-D2-16)
# ---------------------------------------------------------------------------


def create_turn_event_emitter(
    user_id: str,
    chat_id: str,
    message_id: str,
    *,
    wm: Any = None,
    registry: Optional[EchoTurnRegistry] = None,
    task_id: str = "",
    target_client_id: str = "",
) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """Crée l'émetteur de tour routant vers EchoWindowManager et LiveTurnBuffer."""
    manager = wm if wm is not None else get_window_manager()

    async def _emitter(payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        ev_type = str(payload.get("type") or "")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}

        if ev_type == "status":
            raw_kind = str(data.get("kind") or ("major" if data.get("done") else "running"))
            norm_kind = TURN_STATUS_KIND_ALIASES.get(raw_kind, raw_kind)
            if registry is not None and task_id and norm_kind in TURN_PERSISTED_STATUS_KINDS:
                registry.append_live_delta(
                    task_id,
                    chat_id,
                    message_id,
                    status_event={
                        "description": str(data.get("description") or ""),
                        "done": bool(data.get("done", False)),
                        "hidden": bool(data.get("hidden", False)),
                        "kind": norm_kind,
                    },
                )
            if manager is not None and user_id and chat_id:
                await manager.emit_turn_status(
                    user_id,
                    chat_id,
                    message_id,
                    description=str(data.get("description") or ""),
                    done=bool(data.get("done", False)),
                    hidden=bool(data.get("hidden", False)),
                    kind=norm_kind,
                    target_client_id=target_client_id,
                )
            return

        if ev_type in TURN_LEGACY_SIO_DELTA_EVENTS:
            if manager is not None and user_id and chat_id:
                delta_kind = "completion" if ev_type == "chat:completion" else "text"
                await manager.emit_turn_delta(
                    user_id,
                    chat_id,
                    message_id,
                    delta_kind=delta_kind,
                    content=data.get("content"),
                    choices=data.get("choices"),
                    output=data.get("output"),
                    usage=data.get("usage"),
                    done=bool(data.get("done", False)),
                    finish_reason=data.get("finish_reason"),
                    error=data.get("error"),
                    target_client_id=target_client_id,
                )
            return

        if ev_type == "notification":
            if manager is not None and user_id:
                await manager.send_toast(
                    user_id,
                    str(data.get("content") or ""),
                    level=str(data.get("type") or "info"),
                    chat_id=chat_id,
                )
            return

        sub_type = TURN_LEGACY_SIO_META_MAP.get(ev_type, ev_type)
        if sub_type in ECHO_WM_TURN_META_SUBTYPES and manager is not None and user_id and chat_id:
            await manager.emit_turn_meta(
                user_id,
                chat_id,
                sub_type,
                data,
                message_id=message_id or None,
                target_client_id=target_client_id,
            )

    return _emitter


def create_turn_event_caller(
    user_id: str,
    chat_id: str,
    message_id: str,
    *,
    session_id: str = "",
    wm: Any = None,
) -> Callable[[dict[str, Any]], Awaitable[Any]]:
    """Crée le caller interactif RPC avec blocage strict en contexte automatisé."""
    manager = wm if wm is not None else get_window_manager()

    async def _caller(payload: dict[str, Any]) -> Any:
        if is_automation_context() or str(session_id or "").startswith(
            TURN_AUTOMATION_SESSION_PREFIX
        ):
            return {"error": TURN_AUTOMATION_BLOCKED_MSG}
        if not isinstance(payload, dict) or manager is None or not user_id:
            return None
        ev_type = str(payload.get("type") or "")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return await manager.request_user_interaction(
            user_id,
            ev_type,
            data,
            chat_id=chat_id,
            message_id=message_id,
        )

    return _caller


def register_post_turn_drain_hook(
    hook: Optional[Callable[[str], Awaitable[Any]]],
) -> None:
    """Enregistre la couture post-tour `echo_scheduler.drain_queued_automations_for_chat`."""
    global _POST_TURN_DRAIN_HOOK
    _POST_TURN_DRAIN_HOOK = hook


async def _trigger_post_turn_drain(chat_id: str) -> None:
    if not chat_id:
        return
    if _POST_TURN_DRAIN_HOOK is not None:
        try:
            await _maybe_await(_POST_TURN_DRAIN_HOOK(chat_id))
        except Exception as exc:
            logger.warning("Échec post_turn_drain_hook sur %s: %s", chat_id, exc)
        return
    try:
        scheduler_mod = importlib.import_module(TURN_POST_TURN_SCHEDULER_MODULE)
        drain_fn = getattr(scheduler_mod, TURN_POST_TURN_SCHEDULER_FN, None)
        if callable(drain_fn):
            await _maybe_await(drain_fn(chat_id))
    except ImportError:
        return
    except Exception as exc:
        logger.warning("Échec drain_queued_automations_for_chat sur %s: %s", chat_id, exc)


def _parse_json_list_from_text(text: str) -> list[str]:
    parsed = _safe_json_loads(text)
    if isinstance(parsed, dict):
        for key in ("follow_ups", "tags", "items"):
            if isinstance(parsed.get(key), list):
                return [str(x).strip() for x in parsed[key] if str(x).strip()]
    if isinstance(parsed, list):
        return [str(x).strip() for x in parsed if str(x).strip()]
    match = TURN_JSON_ARRAY_RE.search(text or "")
    if match:
        nested = _safe_json_loads(match.group(0))
        if isinstance(nested, list):
            return [str(x).strip() for x in nested if str(x).strip()]
    obj_match = TURN_JSON_OBJECT_RE.search(text or "")
    if obj_match:
        nested_obj = _safe_json_loads(obj_match.group(0))
        if isinstance(nested_obj, dict):
            for key in ("follow_ups", "tags", "items"):
                if isinstance(nested_obj.get(key), list):
                    return [str(x).strip() for x in nested_obj[key] if str(x).strip()]
    return []


async def background_tasks_handler(
    *,
    pipe_instance: Any,
    user: Optional[dict[str, Any]],
    chat_id: str,
    message_id: str,
    messages: list[dict[str, Any]],
    features: Optional[dict[str, Any]] = None,
    templates: Optional[dict[str, str]] = None,
    wm: Any = None,
    request: Any = None,
    persist_title_fn: Optional[Callable[[str, str], Any]] = None,
    persist_tags_fn: Optional[Callable[[str, list[str]], Any]] = None,
) -> dict[str, Any]:
    """Exécute les tâches arrière-plan (`follow_up`, `title`, `tags`) anti-injection."""
    enabled = features if isinstance(features, dict) else {}
    tpls = templates if isinstance(templates, dict) else {}
    manager = wm if wm is not None else get_window_manager()
    user_id = str(_extract_user_field(user, "id", "") or "")
    results: dict[str, Any] = {}

    if enabled.get("follow_up_generation"):
        tpl = tpls.get("follow_up_generation") or "Generate follow-ups as JSON array:\n{{MESSAGES}}"
        prompt_txt = await follow_up_generation_template(tpl, messages, user=user)
        raw = await run_fast_track_task(
            pipe_instance,
            "follow_up_generation",
            prompt_txt,
            user=user,
            request=request,
        )
        follow_ups = _parse_json_list_from_text(raw)
        results["follow_ups"] = follow_ups
        if manager is not None and user_id and chat_id:
            await manager.emit_turn_meta(
                user_id,
                chat_id,
                "follow_ups",
                {"follow_ups": follow_ups},
                message_id=message_id or None,
            )

    if enabled.get("title_generation") and is_saved_chat_id(chat_id):
        tpl = tpls.get("title_generation") or "Generate a concise title:\n{{MESSAGES}}"
        prompt_txt = await title_generation_template(tpl, messages, user=user)
        title = (
            await run_fast_track_task(
                pipe_instance,
                "title_generation",
                prompt_txt,
                user=user,
                request=request,
            )
        ).strip().strip('"')
        results["title"] = title
        if title and callable(persist_title_fn):
            await _maybe_await(persist_title_fn(chat_id, title))
        if manager is not None and user_id and chat_id and title:
            await manager.emit_turn_meta(
                user_id,
                chat_id,
                "title",
                {"title": title},
                message_id=message_id or None,
            )

    if enabled.get("tags_generation"):
        tpl = tpls.get("tags_generation") or "Generate tags as JSON array:\n{{MESSAGES}}"
        prompt_txt = await tags_generation_template(tpl, messages, user=user)
        raw = await run_fast_track_task(
            pipe_instance,
            "tags_generation",
            prompt_txt,
            user=user,
            request=request,
        )
        tags = _parse_json_list_from_text(raw)
        results["tags"] = tags
        if tags and callable(persist_tags_fn):
            await _maybe_await(persist_tags_fn(chat_id, tags))
        if manager is not None and user_id and chat_id:
            await manager.emit_turn_meta(
                user_id,
                chat_id,
                "tags",
                {"tags": tags},
                message_id=message_id or None,
            )

    return results


async def run_chat_turn(
    *,
    form_data: dict[str, Any],
    user: Optional[dict[str, Any]],
    pipe_instance: Any,
    filter_entries: Optional[Sequence[FilterEntry]] = None,
    tools_map: Optional[dict[str, dict[str, Any]]] = None,
    tool_ids: Optional[list[str]] = None,
    enabled_filter_ids: Optional[Iterable[str]] = None,
    model_info: Optional[dict[str, Any]] = None,
    request: Any = None,
    wm: Any = None,
    registry: Optional[EchoTurnRegistry] = None,
    save_to_chat: bool = True,
    is_new_chat: bool = False,
    background_features: Optional[dict[str, Any]] = None,
    approval_mode: str = "full",
    approved_fingerprints: Optional[set[str]] = None,
    auto_requires_approval_fn: Optional[Callable[[str, dict[str, Any]], bool]] = None,
    resume_payload: Optional[dict[str, Any]] = None,
    persist_hooks: Optional[dict[str, Callable[..., Any]]] = None,
    max_tool_iterations: int = TURN_MAX_TOOL_ITERATIONS,
) -> dict[str, Any]:
    """Orchestre un cycle de tour complet ECHO V7 sous verrou par chat_id."""
    del resume_payload
    reg = registry if registry is not None else get_turn_registry()
    manager = wm if wm is not None else get_window_manager()
    hooks = persist_hooks if isinstance(persist_hooks, dict) else {}

    work_data = copy.deepcopy(form_data or {})
    meta = work_data.setdefault("metadata", {})
    if not isinstance(meta, dict):
        meta = {}
        work_data["metadata"] = meta

    user_dict = _user_to_dict(user)
    user_id = str(user_dict.get("id") or "")
    chat_id = str(work_data.get("chat_id") or meta.get("chat_id") or uuid.uuid4().hex)
    message_id = str(
        work_data.get("id")
        or meta.get("message_id")
        or uuid.uuid4().hex
    )
    task_id = str(meta.get("task_id") or uuid.uuid4().hex)
    model_id = str(work_data.get("model") or TURN_ORCHESTRATOR_MODEL_ID)
    target_client_id = str(meta.get("client_id") or "")
    session_id = str(meta.get("session_id") or "")
    saved_chat = bool(save_to_chat and is_saved_chat_id(chat_id))

    emitter = create_turn_event_emitter(
        user_id,
        chat_id,
        message_id,
        wm=manager,
        registry=reg,
        task_id=task_id,
        target_client_id=target_client_id,
    )
    caller = create_turn_event_caller(
        user_id,
        chat_id,
        message_id,
        session_id=session_id,
        wm=manager,
    )
    events = EchoEvents(
        emitter=emitter,
        caller=caller,
        user_id=user_id,
        chat_id=chat_id,
        message_id=message_id,
        session_id=session_id,
    )
    accumulator = DeltaAccumulator(
        user_id=user_id,
        chat_id=chat_id,
        message_id=message_id,
        task_id=task_id,
        wm=manager,
        registry=reg,
        target_client_id=target_client_id,
    )

    paused_for_approval = False
    finish_reason = TURN_FINISH_REASON_STOP
    error_msg: Optional[str] = None
    output_items: list[dict[str, Any]] = []
    usage_total: dict[str, Any] = {}
    failure_history: dict[str, int] = {}

    lock = get_chat_turn_lock(chat_id)
    try:
        async with lock:
            started_at = time.time()
            meta["response_started_at"] = started_at
            meta["done"] = False
            try:
                # 1. Persistance initiale (nouveau chat vs tour sur chat existant)
                if saved_chat:
                    raw_files = work_data.get("files") or meta.get("files") or []
                    file_ids = [
                        str(f["id"])
                        for f in raw_files
                        if isinstance(f, dict) and f.get("id")
                    ]
                    if is_new_chat:
                        insert_new_fn = hooks.get("insert_new_chat")
                        if callable(insert_new_fn):
                            await _maybe_await(insert_new_fn(chat_id, user_id, work_data))
                        else:
                            await HostChats.insert_new_chat(chat_id, user_id, {"chat": work_data})
                        if file_ids:
                            insert_files_fn = hooks.get("insert_chat_files")
                            if callable(insert_files_fn):
                                await _maybe_await(
                                    insert_files_fn(chat_id, message_id, file_ids, user_id)
                                )
                            else:
                                await HostChats.insert_chat_files(
                                    chat_id, message_id, file_ids, user_id
                                )
                        if manager is not None and user_id:
                            await manager.emit_turn_meta(
                                user_id,
                                chat_id,
                                "list",
                                {"chat_id": chat_id, "message_id": message_id},
                                message_id=message_id,
                            )
                    else:
                        insert_turn_fn = hooks.get("insert_chat_turn")
                        if callable(insert_turn_fn):
                            await _maybe_await(insert_turn_fn(chat_id, message_id, work_data))
                        else:
                            messages_list = work_data.get("messages") or []
                            last_user_msg = (
                                messages_list[-1]
                                if messages_list and isinstance(messages_list[-1], dict)
                                else {"role": "user", "content": ""}
                            )
                            asst_stub = {
                                "id": message_id,
                                "role": "assistant",
                                "content": "",
                                "done": False,
                                "meta": {"response_started_at": started_at},
                            }
                            await HostChats.insert_chat_turn(
                                chat_id, last_user_msg, asst_stub, user_id=user_id
                            )
                        if manager is not None and user_id:
                            await manager.emit_turn_meta(
                                user_id,
                                chat_id,
                                "messages",
                                {"chat_id": chat_id, "message_id": message_id},
                                message_id=message_id,
                            )

                if manager is not None and user_id and chat_id:
                    await manager.emit_chat_active(
                        user_id,
                        chat_id,
                        active=True,
                        message_id=message_id,
                        task_ids=[task_id],
                    )

                # 2. Normalisation messages & paramètres modèle
                current_files = work_data.get("files") if isinstance(work_data.get("files"), list) else None
                work_data["messages"] = normalize_messages_for_model(
                    list(work_data.get("messages") or []),
                    model_id=model_id,
                    current_user_files=current_files,
                )
                work_data = apply_model_params_to_body_openai(
                    work_data.get("params") if isinstance(work_data.get("params"), dict) else None,
                    work_data,
                )
                work_data = apply_model_controls(work_data, model_info)

                # 3. Pipeline Filtres Inlet (tri strict priority, toggle, file_handler)
                extra_params: dict[str, Any] = {
                    "__user__": user_dict,
                    "__metadata__": meta,
                    "__event_emitter__": emitter,
                    "__event_call__": caller,
                    "__request__": request,
                    "__chat_id__": chat_id,
                    "__message_id__": message_id,
                    "__model__": model_info or {"id": model_id},
                }
                if filter_entries:
                    work_data, _inlet_flags = await process_filter_functions(
                        request,
                        filter_entries,
                        "inlet",
                        work_data,
                        extra_params,
                        enabled_filter_ids=enabled_filter_ids,
                    )

                # 4. Fusion toolIds & purge skill_ids
                effective_tool_ids = merge_model_tools_and_purge_skills(
                    model_info,
                    list(tool_ids or []),
                    work_data,
                )
                resolved_tools: dict[str, dict[str, Any]] = (
                    dict(tools_map) if isinstance(tools_map, dict) else {}
                )
                if not resolved_tools and effective_tool_ids:
                    resolved_tools = await load_tools_for_turn(
                        effective_tool_ids,
                        user_dict,
                        extra_params,
                        request=request,
                    )

                # 5. Boucle multi-tours Pipe.pipe + streaming + outils Semaphore(5)
                eff_approval_mode = resolve_tool_approval_mode(
                    user=user_dict,
                    metadata=meta,
                    model_info=model_info,
                    default_mode=approval_mode,
                )
                max_iters = max(1, int(max_tool_iterations))
                for _iteration in range(max_iters):
                    round_tool_calls: list[dict[str, Any]] = []
                    stream_error_detected: Optional[str] = None

                    async for raw_chunk in invoke_function_pipe(
                        pipe_instance,
                        work_data,
                        user=user_dict,
                        metadata=meta,
                        event_emitter=emitter,
                        event_call=caller,
                        request=request,
                        tools=resolved_tools,
                        chat_id=chat_id,
                        message_id=message_id,
                    ):
                        detected_err = detect_provider_stream_error(raw_chunk)
                        if detected_err is not None:
                            stream_error_detected = detected_err
                            break
                        parsed = handle_responses_streaming_event(raw_chunk)
                        if parsed["content"] or parsed["reasoning_content"]:
                            accumulator.queue_pending_delta_data(
                                delta_text=parsed["content"],
                                reasoning=parsed["reasoning_content"],
                            )
                            await accumulator.flush_pending_delta_data(
                                threshold=TURN_DELTA_FLUSH_CHAR_THRESHOLD
                            )
                        if parsed["tool_calls"]:
                            round_tool_calls.extend(parsed["tool_calls"])
                        if parsed["usage"]:
                            usage_total = parsed["usage"]
                        if parsed["finish_reason"]:
                            finish_reason = parsed["finish_reason"]

                    # Invariant BLQ-13 : flush obligatoire des deltas AVANT bascule `failed`.
                    if stream_error_detected is not None:
                        await accumulator.flush_pending_delta_data(threshold=0)
                        finish_reason = TURN_FINISH_REASON_FAILED
                        error_msg = stream_error_detected
                        if saved_chat:
                            persist_fn = hooks.get("persist_message")
                            err_patch = {
                                "content": accumulator.accumulated_text,
                                "error": {"content": error_msg},
                                "done": True,
                                "meta": {
                                    "response_started_at": started_at,
                                    "response_ended_at": time.time(),
                                },
                            }
                            if callable(persist_fn):
                                await _maybe_await(persist_fn(chat_id, message_id, err_patch))
                            else:
                                await HostChats.upsert_message_to_chat_by_id_and_message_id(
                                    chat_id, message_id, err_patch
                                )
                        if manager is not None and user_id and chat_id:
                            await manager.emit_turn_delta(
                                user_id,
                                chat_id,
                                message_id,
                                delta_kind="text",
                                error={"content": error_msg},
                                finish_reason=TURN_FINISH_REASON_FAILED,
                                done=True,
                                target_client_id=target_client_id,
                            )
                        break

                    await accumulator.flush_pending_delta_data(threshold=0)

                    if not round_tool_calls:
                        break

                    batch = await execute_tool_calls_batch(
                        round_tool_calls,
                        resolved_tools,
                        events=events,
                        approval_mode=eff_approval_mode,
                        approved_fingerprints=approved_fingerprints,
                        auto_requires_approval_fn=auto_requires_approval_fn,
                        is_saved_chat=saved_chat,
                        failure_history=failure_history,
                        user_id=user_id,
                        chat_id=chat_id,
                        message_id=message_id,
                        wm=manager,
                        persist_fn=(
                            (lambda patch: _maybe_await(hooks["persist_message"](chat_id, message_id, patch)))
                            if callable(hooks.get("persist_message"))
                            else None
                        ),
                    )
                    output_items.extend(batch["output_items"])
                    if batch["paused"]:
                        paused_for_approval = True
                        break

                    # Post-traitement résultats & projection suture bit-perfect
                    processed_items: list[dict[str, Any]] = []
                    for out_item in batch["output_items"]:
                        if out_item.get("type") == "function_call_output":
                            post = process_tool_result(
                                out_item.get("output"),
                                user_id=user_id,
                                chat_id=chat_id,
                            )
                            processed_items.append(
                                {
                                    **out_item,
                                    "output": post["content"],
                                }
                            )
                        else:
                            processed_items.append(out_item)

                    work_data["messages"] = process_messages_with_output(
                        list(work_data.get("messages") or []),
                        processed_items,
                        assistant_message_id=message_id,
                        assistant_ts=started_at,
                    )

                if paused_for_approval:
                    return {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "task_id": task_id,
                        "content": accumulator.accumulated_text,
                        "output": output_items,
                        "done": False,
                        "paused": True,
                        "pending_approval": True,
                        "finish_reason": finish_reason,
                        "error": None,
                    }

                ended_at = time.time()
                meta["response_ended_at"] = ended_at
                meta["done"] = True

                if saved_chat and error_msg is None:
                    persist_fn = hooks.get("persist_message")
                    final_patch = {
                        "content": accumulator.accumulated_text,
                        "output": output_items,
                        "done": True,
                        "meta": {
                            "response_started_at": started_at,
                            "response_ended_at": ended_at,
                        },
                    }
                    if callable(persist_fn):
                        await _maybe_await(persist_fn(chat_id, message_id, final_patch))
                    else:
                        await HostChats.upsert_message_to_chat_by_id_and_message_id(
                            chat_id, message_id, final_patch
                        )

                # 6. Pipeline Filtres Outlet
                if filter_entries and error_msg is None:
                    outlet_payload = dict(work_data)
                    outlet_payload["messages"] = [
                        *list(work_data.get("messages") or []),
                        {
                            "id": message_id,
                            "role": "assistant",
                            "content": accumulator.accumulated_text,
                        },
                    ]
                    outlet_payload, _outlet_flags = await process_filter_functions(
                        request,
                        filter_entries,
                        "outlet",
                        outlet_payload,
                        extra_params,
                        enabled_filter_ids=enabled_filter_ids,
                    )
                    if manager is not None and user_id and chat_id:
                        await manager.emit_turn_meta(
                            user_id,
                            chat_id,
                            "outlet",
                            {"message_id": message_id},
                            message_id=message_id,
                            target_client_id=target_client_id,
                        )

                # 7. Tâches arrière-plan (follow_ups, title, tags)
                if background_features and error_msg is None:
                    await background_tasks_handler(
                        pipe_instance=pipe_instance,
                        user=user_dict,
                        chat_id=chat_id,
                        message_id=message_id,
                        messages=[
                            *list(work_data.get("messages") or []),
                            {"role": "assistant", "content": accumulator.accumulated_text},
                        ],
                        features=background_features,
                        wm=manager,
                        request=request,
                        persist_title_fn=hooks.get("persist_title"),
                        persist_tags_fn=hooks.get("persist_tags"),
                    )

                return {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "task_id": task_id,
                    "content": accumulator.accumulated_text,
                    "output": output_items,
                    "usage": usage_total,
                    "done": True,
                    "paused": False,
                    "finish_reason": finish_reason,
                    "error": error_msg,
                }
            except asyncio.CancelledError:
                cancel_msg = "Tour annulé."
                if saved_chat:
                    cancel_patch = {
                        "content": accumulator.accumulated_text,
                        "error": {"content": cancel_msg},
                        "done": True,
                        "meta": {
                            "response_started_at": started_at,
                            "response_ended_at": time.time(),
                        },
                    }
                    persist_fn = hooks.get("persist_message")
                    if callable(persist_fn):
                        await _maybe_await(persist_fn(chat_id, message_id, cancel_patch))
                await events.error(cancel_msg)
                if manager is not None and user_id and chat_id:
                    await manager.emit_turn_meta(
                        user_id,
                        chat_id,
                        "error",
                        {"error": {"content": cancel_msg}},
                        message_id=message_id,
                    )
                raise
            except Exception as exc:
                err_detail = str(exc) or type(exc).__name__
                logger.exception("Erreur non gérée dans run_chat_turn(%s): %s", chat_id, err_detail)
                if saved_chat:
                    err_patch = {
                        "content": accumulator.accumulated_text,
                        "error": {"content": err_detail},
                        "done": True,
                        "meta": {
                            "response_started_at": started_at,
                            "response_ended_at": time.time(),
                        },
                    }
                    persist_fn = hooks.get("persist_message")
                    if callable(persist_fn):
                        await _maybe_await(persist_fn(chat_id, message_id, err_patch))
                await events.error(err_detail)
                if manager is not None and user_id and chat_id:
                    await manager.emit_turn_meta(
                        user_id,
                        chat_id,
                        "error",
                        {"error": {"content": err_detail}},
                        message_id=message_id,
                    )
                return {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "task_id": task_id,
                    "content": accumulator.accumulated_text,
                    "output": output_items,
                    "usage": usage_total,
                    "done": True,
                    "paused": False,
                    "finish_reason": TURN_FINISH_REASON_FAILED,
                    "error": err_detail,
                }
            finally:
                await events.clear_running()
                reg.clear_live_buffer(task_id)
                if not paused_for_approval and manager is not None and user_id and chat_id:
                    await manager.emit_chat_active(
                        user_id,
                        chat_id,
                        active=False,
                        pending_approval=False,
                        message_id=message_id,
                    )
    finally:
        # Libération impérative du verrou non réentrant asyncio.Lock avant drain_queued_automations_for_chat
        if chat_id and not paused_for_approval:
            await _trigger_post_turn_drain(chat_id)


async def run_chat_completion_internal(
    request: Any,
    form_data: dict[str, Any],
    user: Optional[Any] = None,
) -> Any:
    """Point d'entrée canonique `app.state.CHAT_COMPLETION_HANDLER`."""
    data = copy.deepcopy(form_data or {})
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    pipe_instance = getattr(state, "ECHO_TURN_PIPE", None)
    if pipe_instance is None:
        raise RuntimeError("ECHO_TURN_PIPE non enregistré sur app.state.")

    models_list = data.get("models")
    if isinstance(models_list, list) and len(models_list) > 1:
        fanout_results = await asyncio.gather(
            *(
                run_chat_completion_internal(
                    request,
                    {**data, "model": str(m_id), "models": [str(m_id)]},
                    user=user,
                )
                for m_id in models_list
            )
        )
        return {"responses": list(fanout_results)}

    model_id = str(data.get("model") or TURN_ORCHESTRATOR_MODEL_ID)
    is_stream = bool(data.get("stream", False))
    as_http = bool(data.get("as_http_response", False))
    user_dict = _user_to_dict(user)
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}

    if is_stream:
        raw_iter = invoke_function_pipe(
            pipe_instance,
            data,
            user=user_dict,
            metadata=meta,
            request=request,
        )
        sse_gen = stream_openai_sse_chunks(raw_iter, model=model_id)
        if as_http and StreamingResponse is not None:
            return StreamingResponse(sse_gen, media_type=TURN_SSE_MEDIA_TYPE)
        return sse_gen

    content_parts: list[str] = []
    usage: dict[str, Any] = {}
    finish_reason = TURN_FINISH_REASON_STOP
    async for raw_item in invoke_function_pipe(
        pipe_instance,
        data,
        user=user_dict,
        metadata=meta,
        request=request,
    ):
        err = detect_provider_stream_error(raw_item)
        if err is not None:
            finish_reason = TURN_FINISH_REASON_FAILED
            content_parts.append(err)
            break
        parsed = handle_responses_streaming_event(raw_item)
        if parsed["content"]:
            content_parts.append(parsed["content"])
        if parsed["usage"]:
            usage = parsed["usage"]
        if parsed["finish_reason"]:
            finish_reason = parsed["finish_reason"]

    return build_openai_completion_response(
        "".join(content_parts),
        model=model_id,
        usage=usage,
        finish_reason=finish_reason,
        echo_meta={"chat_id": meta.get("chat_id"), "mode": "turn_engine"},
    )


def register_turn_engine_on_app(
    app: Any,
    *,
    models: Optional[dict[str, Any]] = None,
    handler: Optional[Callable[..., Any]] = None,
    pipe_instance: Any = None,
) -> None:
    """Enregistre `CHAT_COMPLETION_HANDLER`, `MODELS` et `ECHO_TURN_PIPE` sur `app.state`."""
    state = getattr(app, "state", None)
    if state is None:
        raise ValueError("L'objet app doit exposer un attribut state.")
    state.CHAT_COMPLETION_HANDLER = (
        handler if handler is not None else run_chat_completion_internal
    )
    if models is not None:
        state.MODELS = dict(models)
    elif not hasattr(state, "MODELS"):
        state.MODELS = {}
    if pipe_instance is not None:
        state.ECHO_TURN_PIPE = pipe_instance


# ---------------------------------------------------------------------------
# Bloc 10 — Actions Chat & EchoSystemEventBus (F-D2-17, F-D2-18)
# ---------------------------------------------------------------------------


async def execute_chat_action(
    action_id: str,
    body: dict[str, Any],
    user: Optional[dict[str, Any]] = None,
    *,
    action_instance: Any = None,
    metadata: Optional[dict[str, Any]] = None,
    event_emitter: Optional[Callable[..., Any]] = None,
    event_call: Optional[Callable[..., Any]] = None,
    request: Any = None,
    valves: Optional[dict[str, Any]] = None,
    user_valves: Optional[dict[str, Any]] = None,
) -> Any:
    """Exécute une action chat (`Action.action`) avec hydratation Valves et injection sélective."""
    if action_instance is None:
        raise ValueError(f"Instance d'action manquante pour '{action_id}'.")
    _hydrate_instance_valves(action_instance, valves)
    user_copy = _user_to_dict(user)
    if hasattr(action_instance, "UserValves"):
        user_copy["valves"] = _hydrate_user_valves(action_instance, user_valves)
    action_fn = getattr(action_instance, "action")
    candidate_kwargs: dict[str, Any] = {
        "__user__": user_copy,
        "__metadata__": dict(metadata) if isinstance(metadata, dict) else {},
        "__event_emitter__": event_emitter,
        "__event_call__": event_call,
        "__id__": str(action_id or ""),
        "__request__": request,
    }
    kwargs = _filter_callable_kwargs(action_fn, candidate_kwargs)
    return await _maybe_await(action_fn(body, **kwargs))


class NotificationEventSink:
    """Sink asynchrone relayant les événements système vers HostNotifications et WindowManager."""

    def __init__(self, *, wm: Any = None) -> None:
        self.wm = wm

    async def handle(
        self,
        event_name: str,
        payload: dict[str, Any],
        *,
        request: Any = None,
    ) -> None:
        del request
        recipients = payload.get("recipients") if isinstance(payload.get("recipients"), dict) else {}
        actor_id = (payload.get("actor") or {}).get("id") if isinstance(payload.get("actor"), dict) else None
        subject = payload.get("subject") if isinstance(payload.get("subject"), dict) else {}
        if recipients:
            try:
                await HostNotifications.insert_notifications(
                    recipients=recipients,
                    event_key=str(event_name),
                    actor_id=str(actor_id) if actor_id else None,
                    resource_type=str(subject.get("type")) if subject.get("type") else None,
                    resource_id=str(subject.get("id")) if subject.get("id") else None,
                    data=payload.get("data") if isinstance(payload.get("data"), dict) else {},
                )
            except Exception as exc:
                logger.warning("Erreur NotificationEventSink.insert_notifications: %s", exc)

        manager = self.wm if self.wm is not None else get_window_manager()
        target_users: set[str] = set(str(uid) for uid in recipients.keys() if uid)
        if not target_users and actor_id:
            target_users.add(str(actor_id))
        if manager is not None and hasattr(manager, "emit_notifications_changed"):
            for uid in target_users:
                try:
                    await manager.emit_notifications_changed(uid)
                except Exception as exc:
                    logger.warning("Erreur emit_notifications_changed(%s): %s", uid, exc)


class EchoSystemEventBus:
    """Bus d'événements système interne V7 (zéro WebhookEventSink)."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[..., Awaitable[Any]]]] = {}
        self._modules: list[tuple[Any, Optional[set[str]]]] = []
        self._notification_sinks: list[NotificationEventSink] = []

    def subscribe(self, event_name: str, handler: Callable[..., Awaitable[Any]]) -> None:
        bucket = self._handlers.setdefault(str(event_name), [])
        if handler not in bucket:
            bucket.append(handler)

    def unsubscribe(self, event_name: str, handler: Callable[..., Awaitable[Any]]) -> None:
        bucket = self._handlers.get(str(event_name))
        if not bucket:
            return
        self._handlers[str(event_name)] = [h for h in bucket if h is not handler]
        if not self._handlers[str(event_name)]:
            self._handlers.pop(str(event_name), None)

    def register_event_module(
        self,
        event_instance: Any,
        *,
        event_names: Optional[Iterable[str]] = None,
    ) -> None:
        """Enregistre un plugin `Event` exposant `async def event(event, __event_name__=..., __request__=...)`."""
        names_set = {str(n) for n in event_names} if event_names is not None else None
        self._modules.append((event_instance, names_set))

    def register_notification_sink(self, sink: NotificationEventSink) -> None:
        if sink not in self._notification_sinks:
            self._notification_sinks.append(sink)

    async def publish(
        self,
        event_name: str,
        payload: dict[str, Any],
        *,
        request: Any = None,
    ) -> list[Any]:
        """Publie un événement système vers les abonnés, modules plugin et NotificationEventSinks."""
        ev_name = str(event_name or "")
        results: list[Any] = []
        call_extra: dict[str, Any] = {
            "__event_name__": ev_name,
            "__request__": request,
        }

        for handler in list(self._handlers.get(ev_name, ())):
            try:
                kwargs = _filter_callable_kwargs(handler, call_extra)
                results.append(await _maybe_await(handler(payload, **kwargs)))
            except Exception as exc:
                logger.warning("Erreur handler EchoSystemEventBus '%s': %s", ev_name, exc)

        for module_instance, names_filter in list(self._modules):
            if names_filter is not None and ev_name not in names_filter:
                continue
            event_fn = getattr(module_instance, "event", None)
            if not callable(event_fn):
                continue
            try:
                kwargs = _filter_callable_kwargs(event_fn, call_extra)
                results.append(await _maybe_await(event_fn(payload, **kwargs)))
            except Exception as exc:
                logger.warning("Erreur module Event '%s': %s", ev_name, exc)

        for sink in list(self._notification_sinks):
            try:
                await sink.handle(ev_name, payload, request=request)
            except Exception as exc:
                logger.warning("Erreur NotificationEventSink '%s': %s", ev_name, exc)

        return results

    def reset(self) -> None:
        self._handlers.clear()
        self._modules.clear()
        self._notification_sinks.clear()


def get_system_event_bus() -> EchoSystemEventBus:
    """Retourne le singleton global EchoSystemEventBus."""
    global _SYSTEM_EVENT_BUS_INSTANCE
    if _SYSTEM_EVENT_BUS_INSTANCE is None:
        with _SYSTEM_EVENT_BUS_LOCK:
            if _SYSTEM_EVENT_BUS_INSTANCE is None:
                _SYSTEM_EVENT_BUS_INSTANCE = EchoSystemEventBus()
    return _SYSTEM_EVENT_BUS_INSTANCE
