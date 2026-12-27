# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO CODE WORKER API
VERSION : 6.69.5.1
AUTEUR : Wilfried BARNAVON
DATE MAJ : 2026-12-27

================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Correction du flag CLI esbuild (--loader:.ts=ts) pour le pré-linting des fichiers .ts sur disque.
# 6.69.4.1: Pré-linter .ts migré vers esbuild CLI (compat TypeScript 7), PYTHONPATH/NODE_PATH mutualisés pour .sh et défaut /wait_ready aligné sur ECHO_CANVAS_READY_TIMEOUT_SEC.
# 6.69.1.1: Résolution auto go.mod/replace pour le module Go sandbox echo/echomonitor et symlink /echo_libs_sandbox.
# 6.69.0.1: Alignement du défaut max_output_length de /execute sur ECHO_MAX_TOOL_TEXT_OUTPUT_CHARS.
# 6.68.33.1: Support TypeScript (.ts via tsx) et Go (.go via go -C run), garde anti-flag dependencies et env Go isolé dans /.deps/go.

import asyncio
import errno
import json
import logging
import logging.config
import orjson
import os
import platform
import posixpath
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
import uuid

for _echo_libs_candidate in ("/app/echo_libs", str(Path(__file__).resolve().parent.parent / "14-owui-libs")):
    if os.path.isdir(_echo_libs_candidate) and _echo_libs_candidate not in sys.path:
        sys.path.insert(0, _echo_libs_candidate)

from echo_constants import (  # noqa: E402
    ECHO_CANVAS_IDLE_TTL_SEC,
    ECHO_CANVAS_MAX_LIFETIME_SEC,
    ECHO_CANVAS_READY_TIMEOUT_SEC,
    ECHO_MAX_TOOL_TEXT_OUTPUT_CHARS,
    SANDBOX_FINISHED_JOBS_MAX_PER_CHAT,
    SANDBOX_FINISHED_JOBS_TTL_SEC,
    SANDBOX_MAX_CONCURRENT_JOBS_GLOBAL,
    SANDBOX_MAX_CONCURRENT_JOBS_PER_CHAT,
    TERMINAL_DEAD_RETENTION_SEC,
    TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
    TERMINAL_DEFAULT_READ_LINES,
    TERMINAL_DEFAULT_WAIT_MS,
    TERMINAL_LOCAL_IDLE_TTL_SEC as _SSOT_TERMINAL_LOCAL_IDLE_TTL_SEC,
    TERMINAL_MAX_BUFFER_BYTES,
    TERMINAL_MAX_EXEC_TIMEOUT_SEC,
    TERMINAL_MAX_GLOBAL as _SSOT_TERMINAL_MAX_GLOBAL,
    TERMINAL_MAX_LOCAL_PER_CHAT as _SSOT_TERMINAL_MAX_LOCAL_PER_CHAT,
    TERMINAL_MAX_READ_LINES as _SSOT_TERMINAL_MAX_READ_LINES,
    TERMINAL_MAX_WAIT_MS,
)
from echo_terminal_codec import strip_exec_sentinels  # noqa: E402

try:
    from echo_telemetry import configure_echo_logging, EchoTraceASGIMiddleware  # noqa: E402
except ImportError:
    configure_echo_logging = None
    EchoTraceASGIMiddleware = None

from flask import Flask, jsonify, request  # pyright: ignore[reportMissingImports]
import httpx
from starlette.applications import Starlette
from starlette.middleware.wsgi import WSGIMiddleware
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
import uvicorn

try:
    import websockets
    from websockets.exceptions import ConnectionClosed as _WsConnectionClosed
except ImportError:
    websockets = None
    _WsConnectionClosed = Exception

# Configuration des logs pour voir qui fait quoi dans la console Docker

if os.path.exists('/app/logging.json'):
    with open('/app/logging.json', 'rb') as f:
        logging.config.dictConfig(orjson.loads(f.read()))
else:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
if configure_echo_logging is not None:
    configure_echo_logging("echo-coding-worker")
logger = logging.getLogger(__name__)


class RateLimitHealthCheckFilter(logging.Filter):
    def __init__(self, rate_limit_seconds=300):
        super().__init__()
        self.rate_limit_seconds = rate_limit_seconds
        self.last_logged = 0

    def filter(self, record):
        try:
            msg = record.getMessage()
            if "GET /health" in msg:
                now = time.time()
                if now - self.last_logged >= self.rate_limit_seconds:
                    self.last_logged = now
                    return True
                return False
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)
        return True


logging.getLogger("werkzeug").addFilter(RateLimitHealthCheckFilter())

app = Flask(__name__)

MAX_CONCURRENT_JOBS_PER_CHAT = int(os.environ.get("SANDBOX_MAX_CONCURRENT_JOBS_PER_CHAT", SANDBOX_MAX_CONCURRENT_JOBS_PER_CHAT))
MAX_CONCURRENT_JOBS_GLOBAL = int(os.environ.get("SANDBOX_MAX_CONCURRENT_JOBS_GLOBAL", SANDBOX_MAX_CONCURRENT_JOBS_GLOBAL))
FINISHED_JOBS_MAX_PER_CHAT = SANDBOX_FINISHED_JOBS_MAX_PER_CHAT
FINISHED_JOBS_TTL_SEC = SANDBOX_FINISHED_JOBS_TTL_SEC
DEFAULT_BG_IDLE_TTL_SEC = float(os.environ.get("SANDBOX_BG_IDLE_TTL_SEC", ECHO_CANVAS_IDLE_TTL_SEC))
DEFAULT_BG_MAX_LIFETIME_SEC = float(os.environ.get("SANDBOX_BG_MAX_LIFETIME_SEC", ECHO_CANVAS_MAX_LIFETIME_SEC))
TERMINAL_LOCAL_IDLE_TTL_SEC = _SSOT_TERMINAL_LOCAL_IDLE_TTL_SEC
TERMINAL_MAX_READ_LINES = _SSOT_TERMINAL_MAX_READ_LINES
TERMINAL_MAX_LOCAL_PER_CHAT = int(os.environ.get("TERMINAL_MAX_LOCAL_PER_CHAT", _SSOT_TERMINAL_MAX_LOCAL_PER_CHAT))
TERMINAL_MAX_GLOBAL = int(os.environ.get("TERMINAL_MAX_GLOBAL", _SSOT_TERMINAL_MAX_GLOBAL))
ECHO_WEBUI_INTERNAL_URL = os.environ.get("ECHO_WEBUI_INTERNAL_URL", "http://echo-webui:8080").rstrip("/")
DEPS_INSTALL_TIMEOUT_SEC = 300

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])")

_SPAWN_REQUEST_QUEUE: "queue.Queue[tuple[Any, queue.Queue]]" = queue.Queue()


def _immortal_spawner_loop() -> None:
    """Thread résident immortel garantissant que PR_SET_PDEATHSIG (--die-with-parent) reste lié à la vie du processus."""
    while True:
        fn, reply_q = _SPAWN_REQUEST_QUEUE.get()
        try:
            reply_q.put((True, fn()))
        except BaseException as exc:
            reply_q.put((False, exc))


_IMMORTAL_SPAWN_THREAD = threading.Thread(
    target=_immortal_spawner_loop,
    name="echo-immortal-bwrap-spawner",
    daemon=True,
)
_IMMORTAL_SPAWN_THREAD.start()


def _spawn_on_immortal_thread(fn):
    """Exécute un subprocess.Popen sur le thread immortel hors des WorkerThreads éphémères (anyio MAX_IDLE_TIME=10s)."""
    reply_q: queue.Queue = queue.Queue(maxsize=1)
    _SPAWN_REQUEST_QUEUE.put((fn, reply_q))
    ok, payload = reply_q.get()
    if not ok:
        raise payload
    return payload


def _strip_ansi_and_cr(raw_text: str) -> str:
    """Retire les séquences ANSI (CSI/OSC) et résout les retours chariot \\r sans casser \\r\\n."""
    if not raw_text:
        return ""
    cleaned = _ANSI_ESCAPE_RE.sub("", raw_text).replace("\r\n", "\n")
    resolved_lines: list[str] = []
    for line in cleaned.split("\n"):
        if "\r" in line:
            parts = line.split("\r")
            non_empty = [p for p in parts if p != ""]
            resolved_lines.append(parts[-1] if parts[-1] != "" else (non_empty[-1] if non_empty else ""))
        else:
            resolved_lines.append(line)
    return "\n".join(resolved_lines)

_JOBS_REGISTRY = {}
_JOBS_LOCK = threading.Lock()
_DEPS_LOCKS = {}
_DEPS_LOCKS_GUARD = threading.Lock()


def _sanitize_id(val, default="system"):
    if not val:
        return default
    cleaned = "".join(x for x in str(val) if x.isalnum() or x in "-_")
    return cleaned or default


def _get_session_deps_lock(user_id, chat_id):
    key = f"{user_id}:{chat_id}"
    with _DEPS_LOCKS_GUARD:
        if key not in _DEPS_LOCKS:
            _DEPS_LOCKS[key] = threading.Lock()
        return _DEPS_LOCKS[key]


def _get_sandbox_dir(user_id, chat_id):
    if user_id != 'system' and chat_id:
        safe_uid = _sanitize_id(user_id)
        safe_cid = _sanitize_id(chat_id, default="")
        if not safe_cid:
            return None
        return f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/codex/sandbox"
    return None


def _notify_webui_sandbox_event(callback_token: str, payload: dict) -> None:
    """Émet de manière non-bloquante un événement sandbox vers le backend Open WebUI."""
    token = str(callback_token or "").strip()
    if not token or not isinstance(payload, dict):
        return
    url = f"{ECHO_WEBUI_INTERNAL_URL}/echo/v1/wm/internal/sandbox_event"
    body = orjson.dumps(payload)

    def _send():
        try:
            with httpx.Client(timeout=2.5) as client:
                client.post(
                    url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-Echo-Callback-Token": token,
                    },
                )
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)

    threading.Thread(target=_send, daemon=True, name="echo-sandbox-cb").start()


def _allocate_ephemeral_port() -> int:
    for _ in range(16):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            if port != 5000:
                return port
    return 0


class CanvasRunHub:
    """
    Bus IPC mémoire + serveur Socket Unix (AF_UNIX / repli AF_INET) par run_id
    entre le bwrap Sandbox et le Hub Worker (display, expose_app, window_closed).
    """

    _HEADER_STRUCT = struct.Struct(">II")

    def __init__(self, run_id, user_id="", chat_id="", is_background=False, callback_token=""):
        self.run_id = str(run_id)
        self.user_id = str(user_id or "")
        self.chat_id = str(chat_id or "")
        self.is_background = bool(is_background)
        self.callback_token = str(callback_token or "").strip()
        self.safe_rid = _sanitize_id(self.run_id, default=uuid.uuid4().hex[:8])
        self.ipc_dir = os.path.join(tempfile.gettempdir(), "echo_ipc", self.safe_rid)
        self.app_sock_dir = os.path.join(self.ipc_dir, "app")
        self.sock_path = None
        self.sandbox_sock_env = "/run/echo_ipc.sock"
        self.is_unix_sock = False
        self.allocated_port = None
        self.job_pgid = None

        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.frames = {}
        self.app_targets = {}
        self._verified_tcp_inodes = set()
        self.closed_windows = set()

        self.ready_or_display_event = threading.Event()

        self._job_ref = None
        self._server_sock = None
        self._active_client = None
        self._closed = False
        self._job_state = "running"
        self._exit_code = None

    def attach_job(self, job):
        with self.lock:
            self._job_ref = job

    def _touch_activity(self, ts=None):
        job = self._job_ref
        if job is not None:
            now = ts if ts is not None else time.time()
            with job["lock"]:
                job["last_activity_at"] = now

    def start(self):
        os.makedirs(self.ipc_dir, exist_ok=True)
        try:
            os.chmod(self.ipc_dir, 0o755)
        except OSError:
            pass
        os.makedirs(self.app_sock_dir, exist_ok=True)
        try:
            os.chmod(self.app_sock_dir, 0o777)
        except OSError:
            pass
        if not self.allocated_port:
            self.allocated_port = _allocate_ephemeral_port()

        if hasattr(socket, "AF_UNIX") and os.environ.get("ECHO_IPC_FORCE_TCP") != "1":
            sock_path = os.path.join(self.ipc_dir, "ipc.sock")
            if os.path.exists(sock_path):
                try:
                    os.remove(sock_path)
                except OSError:
                    pass
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            os.chmod(sock_path, 0o666)
            srv.listen(8)
            self.sock_path = sock_path
            self.sandbox_sock_env = "/run/echo_ipc.sock"
            self.is_unix_sock = True
        else:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(8)
            port = srv.getsockname()[1]
            self.sock_path = None
            self.sandbox_sock_env = f"tcp://127.0.0.1:{port}"
            self.is_unix_sock = False

        self._server_sock = srv
        t = threading.Thread(target=self._accept_loop, daemon=True, name=f"canvas-ipc-{self.safe_rid}")
        t.start()

    @staticmethod
    def _recv_exact(conn, n):
        chunks = []
        remaining = n
        while remaining > 0:
            chunk = conn.recv(remaining)
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    @classmethod
    def _encode_uds_frame(cls, meta, binary=b""):
        meta_bytes = orjson.dumps(meta)
        bin_bytes = bytes(binary) if binary else b""
        return cls._HEADER_STRUCT.pack(len(meta_bytes), len(bin_bytes)) + meta_bytes + bin_bytes

    def _accept_loop(self):
        srv = self._server_sock
        while srv is not None and not self._closed:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            with self.write_lock:
                self._active_client = conn
            with self.lock:
                closed_snap = list(self.closed_windows)
            for wid in closed_snap:
                self._send_frame_to_conn(conn, {"type": "window_closed", "window_id": wid})
            t = threading.Thread(
                target=self._client_reader,
                args=(conn,),
                daemon=True,
                name=f"canvas-cli-{self.safe_rid}",
            )
            t.start()

    def _send_frame_to_conn(self, conn, meta, binary=b""):
        frame = self._encode_uds_frame(meta, binary)
        with self.write_lock:
            if conn is None or self._closed:
                return False
            try:
                conn.sendall(frame)
                return True
            except OSError:
                if self._active_client is conn:
                    self._active_client = None
                try:
                    conn.close()
                except OSError:
                    pass
                return False

    def send_to_sandbox(self, meta, binary=b""):
        if not isinstance(meta, dict):
            return False
        with self.write_lock:
            conn = self._active_client
        if conn is None:
            return False
        return self._send_frame_to_conn(conn, meta, binary)

    def close_windows(self, window_ids):
        if isinstance(window_ids, str):
            wids = [window_ids]
        else:
            wids = [str(w) for w in (window_ids or []) if w]
        if not wids:
            wids = ["default"]
        for wid in wids:
            with self.lock:
                self.closed_windows.add(wid)
            self.send_to_sandbox({"type": "window_closed", "window_id": wid}, b"")

    def _client_reader(self, conn):
        try:
            while not self._closed:
                header = self._recv_exact(conn, self._HEADER_STRUCT.size)
                if header is None:
                    break
                meta_len, bin_len = self._HEADER_STRUCT.unpack(header)
                meta_raw = self._recv_exact(conn, meta_len) if meta_len > 0 else b"{}"
                if meta_raw is None:
                    break
                bin_raw = self._recv_exact(conn, bin_len) if bin_len > 0 else b""
                if bin_len > 0 and bin_raw is None:
                    break
                try:
                    meta = orjson.loads(meta_raw)
                except Exception:
                    continue
                if not isinstance(meta, dict):
                    continue

                mtype = meta.get("type")
                wid = str(meta.get("window_id") or "default")
                if mtype == "display":
                    html_str = bin_raw.decode("utf-8", errors="replace") if bin_raw else (meta.get("html") or "")
                    title = meta.get("title", "ECHO Sandbox Monitor")
                    width = meta.get("width", "100%")
                    height = meta.get("height", "400px")
                    ts = time.time()
                    with self.lock:
                        self.frames[wid] = {
                            "id": wid,
                            "title": title,
                            "width": width,
                            "height": height,
                            "html": html_str,
                            "mode": "srcdoc",
                            "window_id": wid,
                            "updated_at": ts,
                        }
                        frame_obj = dict(self.frames[wid])
                    self._touch_activity(ts)
                    self.ready_or_display_event.set()
                    if self.is_background and self.callback_token:
                        _notify_webui_sandbox_event(
                            self.callback_token,
                            {
                                "event": "frame_upsert",
                                "user_id": self.user_id,
                                "chat_id": self.chat_id,
                                "run_id": self.run_id,
                                "frame": frame_obj,
                            },
                        )
                elif mtype == "expose_app":
                    raw_target = str(meta.get("target") or "").strip()
                    resolved_target = None
                    if raw_target.startswith("uds:"):
                        raw_path = raw_target[4:].strip()
                        sock_name = os.path.basename(raw_path)
                        if sock_name and sock_name not in (".", ".."):
                            safe_uds_path = os.path.join(self.app_sock_dir, sock_name)
                            resolved_target = ("uds", safe_uds_path)
                    elif raw_target.startswith("tcp:"):
                        try:
                            port = int(raw_target[4:].strip())
                        except (TypeError, ValueError):
                            port = 0
                        if 1024 <= port <= 65535 and port != 5000:
                            resolved_target = ("tcp", port)
                    if resolved_target is None:
                        continue
                    title = meta.get("title", "Application Sandbox")
                    width = meta.get("width", "100%")
                    height = meta.get("height", "600px")
                    ts = time.time()
                    with self.lock:
                        self.app_targets[wid] = resolved_target
                        self.frames[wid] = {
                            "id": wid,
                            "title": title,
                            "width": width,
                            "height": height,
                            "html": "",
                            "mode": "app_proxy",
                            "window_id": wid,
                            "updated_at": ts,
                        }
                        frame_obj = dict(self.frames[wid])
                    self._touch_activity(ts)
                    self.ready_or_display_event.set()
                    if self.is_background and self.callback_token:
                        _notify_webui_sandbox_event(
                            self.callback_token,
                            {
                                "event": "frame_upsert",
                                "user_id": self.user_id,
                                "chat_id": self.chat_id,
                                "run_id": self.run_id,
                                "frame": frame_obj,
                            },
                        )
        except OSError:
            pass
        finally:
            with self.write_lock:
                if self._active_client is conn:
                    self._active_client = None
            try:
                conn.close()
            except OSError:
                pass

    def get_frames_list(self):
        with self.lock:
            return list(self.frames.values())

    def mark_job_finished(self, job_state, exit_code):
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self._job_state = job_state
            self._exit_code = exit_code
            window_ids = list(self.frames.keys())
        self.ready_or_display_event.set()
        if self.callback_token and (self.is_background or window_ids):
            _notify_webui_sandbox_event(
                self.callback_token,
                {
                    "event": "run_finished",
                    "user_id": self.user_id,
                    "chat_id": self.chat_id,
                    "run_id": self.run_id,
                    "state": job_state,
                    "exit_code": exit_code,
                    "window_ids": window_ids,
                },
            )

        with self.write_lock:
            if self._active_client is not None:
                try:
                    self._active_client.close()
                except OSError:
                    pass
                self._active_client = None
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        shutil.rmtree(self.ipc_dir, ignore_errors=True)


def _kill_process_group(proc):
    if not proc:
        return
    if proc.poll() is None:
        try:
            if hasattr(os, "killpg"):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def _prune_finished_jobs_unlocked(safe_uid, safe_cid):
    now = time.time()
    prefix = f"{safe_uid}:{safe_cid}:"
    expired_keys = [
        k for k, j in _JOBS_REGISTRY.items()
        if j["state"] != "running" and j.get("ended_at") and (now - j["ended_at"] > FINISHED_JOBS_TTL_SEC)
    ]
    for k in expired_keys:
        del _JOBS_REGISTRY[k]

    chat_finished = [
        (k, j) for k, j in _JOBS_REGISTRY.items()
        if k.startswith(prefix) and j["state"] != "running"
    ]
    if len(chat_finished) > FINISHED_JOBS_MAX_PER_CHAT:
        chat_finished.sort(key=lambda item: item[1].get("ended_at") or 0.0)
        for k, _ in chat_finished[: len(chat_finished) - FINISHED_JOBS_MAX_PER_CHAT]:
            del _JOBS_REGISTRY[k]


def _stream_reader(pipe, buf_list, size_ref, lock, max_len, is_stdout=True):
    try:
        for line in iter(pipe.readline, ""):
            if not line:
                break
            with lock:
                rem = max_len - size_ref[0]
                if rem > 0:
                    piece = line[:rem]
                    buf_list.append(piece)
                    size_ref[0] += len(piece)
                    if len(line) > rem and is_stdout:
                        limit_kb = max_len // 1024
                        buf_list.append(
                            f"\n[Avertissement ECHO : Sortie console tronquée à {limit_kb}Ko. "
                            "Privilégier echo_monitor.display() pour les payloads massifs]."
                        )
    except Exception:
        pass
    finally:
        try:
            pipe.close()
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)


def _job_lifecycle_watcher(job):
    proc = job["proc"]
    timeout_sec = job["timeout_sec"]
    hub = job.get("canvas_hub")
    if not job.get("background"):
        try:
            proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            with job["lock"]:
                if job["state"] == "running":
                    job["state"] = "timeout"
                    job["error_msg"] = f"Timeout ({timeout_sec}s) dépassé."
    else:
        while True:
            try:
                proc.wait(timeout=1.0)
                break
            except subprocess.TimeoutExpired:
                now = time.time()
                should_kill = False
                with job["lock"]:
                    if job["state"] != "running":
                        break
                    if now - job["last_activity_at"] >= job["idle_ttl_sec"]:
                        job["state"] = "timeout"
                        job["error_msg"] = f"Serveur arrêté après inactivité ({int(job['idle_ttl_sec'])}s)."
                        should_kill = True
                    elif now - job["started_at"] >= job["max_lifetime_sec"]:
                        job["state"] = "timeout"
                        job["error_msg"] = f"Durée maximale serveur dépassée ({int(job['max_lifetime_sec'])}s)."
                        should_kill = True

                if should_kill:
                    _kill_process_group(proc)
                    break

    for t in (job.get("t_out"), job.get("t_err")):
        if t:
            t.join(timeout=2.0)

    rc = proc.poll()

    with job["lock"]:
        job["exit_code"] = rc
        job["ended_at"] = time.time()
        if job["state"] == "running":
            stderr_str = "".join(job["stderr_buf"])
            if stderr_str or (rc is not None and rc != 0):
                job["state"] = "error"
            else:
                job["state"] = "completed"
        final_state = job["state"]

    if hub is not None:
        hub.mark_job_finished(final_state, rc)

    job["done_event"].set()
    CHAT_PID_NS_MANAGER.prune_idle_namespaces()


def _build_job_response(job):
    hub = job.get("canvas_hub")
    canvas_frames = hub.get_frames_list() if hub is not None else []
    ui_ready = bool(canvas_frames)

    with job["lock"]:
        stdout_str = "".join(job["stdout_buf"])
        stderr_str = "".join(job["stderr_buf"])
        state = job["state"]
        rc = job["exit_code"]
        err_msg = job.get("error_msg") or ""

    if state == "running":
        return {
            "status": "running",
            "state": "running",
            "run_id": job["run_id"],
            "pid": job["pid"],
            "file_path": job["file_path"],
            "output": stdout_str,
            "canvas_frames": canvas_frames,
            "ui_ready": ui_ready,
        }

    status_val = "success" if state == "completed" else ("killed" if state == "killed" else "error")
    res = {
        "status": status_val,
        "state": state,
        "run_id": job["run_id"],
        "pid": job["pid"],
        "exit_code": rc,
        "output": stdout_str,
        "canvas_frames": canvas_frames,
        "ui_ready": ui_ready,
    }
    if stderr_str:
        res["error"] = stderr_str if not err_msg else f"{err_msg}\n{stderr_str}"
    elif err_msg:
        res["error"] = err_msg
    elif rc is not None and rc != 0 and state != "killed":
        res["error"] = f"Process exited with code {rc}"
    return res


_BWRAP_PASSWD_PATH = os.path.join(tempfile.gettempdir(), "echo_bwrap_passwd")
_BWRAP_GROUP_PATH = os.path.join(tempfile.gettempdir(), "echo_bwrap_group")
_CHAT_NS_IDLE_GRACE_SEC = 2.0

_CHAT_NS_REAPER_CODE = """import os
import signal
import sys
import time

sock_fd = int(sys.argv[1])
signal.signal(signal.SIGCHLD, lambda *_: None)
os.write(sock_fd, b"READY")
os.close(sock_fd)
while True:
    try:
        os.waitpid(-1, 0)
    except ChildProcessError:
        time.sleep(0.5)
    except InterruptedError:
        continue
"""


class _ChatPidNamespace:
    """Namespace PID persistant partagé par un couple (user_id, chat_id)."""

    def __init__(
        self,
        key: str,
        user_id: str,
        chat_id: str,
        proc: Any,
        reaper_host_pid: int,
    ):
        self.key = key
        self.user_id = user_id
        self.chat_id = chat_id
        self.proc = proc
        self.reaper_host_pid = int(reaper_host_pid)
        self.in_flight = 0
        self.last_used_at = time.time()

    def is_healthy(self) -> bool:
        return (
            self.proc is not None
            and self.proc.poll() is None
            and self.reaper_host_pid > 1
            and os.path.exists(f"/proc/{self.reaper_host_pid}/ns/pid")
            and os.path.exists(f"/proc/{self.reaper_host_pid}/ns/mnt")
        )


class ChatPidNamespaceManager:
    """Gère le cycle de vie des namespaces PID isolés par conversation."""

    def __init__(self):
        self._namespaces: dict[str, _ChatPidNamespace] = {}
        self._lock = threading.Lock()

    def _is_supported_runtime(self) -> bool:
        if os.name == "nt":
            return False
        if not hasattr(os, "geteuid") or os.geteuid() != 0:
            return False
        return all(shutil.which(bin_name) is not None for bin_name in ("unshare", "nsenter", "bwrap"))

    def _teardown_raw(self, proc: Any) -> None:
        _kill_process_group(proc)

    def _spawn_chat_namespace(self, key: str, safe_uid: str, safe_cid: str) -> _ChatPidNamespace:
        so_passcred = getattr(socket, "SO_PASSCRED", 16)
        scm_credentials = getattr(socket, "SCM_CREDENTIALS", 2)
        ucred_struct = struct.Struct("3i")
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        proc = None
        try:
            parent_sock.setsockopt(socket.SOL_SOCKET, so_passcred, 1)
            parent_sock.settimeout(5.0)
            child_fd = child_sock.fileno()
            reaper_cmd = [
                "unshare",
                "--mount",
                "--propagation",
                "slave",
                "--pid",
                "--fork",
                "--mount-proc",
                sys.executable,
                "-c",
                _CHAT_NS_REAPER_CODE,
                str(child_fd),
            ]
            try:
                proc = _spawn_on_immortal_thread(
                    lambda: subprocess.Popen(
                        reaper_cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        text=True,
                        pass_fds=(child_fd,),
                        start_new_session=True,
                    )
                )
            finally:
                child_sock.close()

            data, ancdata, _, _ = parent_sock.recvmsg(16, socket.CMSG_SPACE(ucred_struct.size))
        except Exception as exc:
            err_msg = ""
            try:
                if proc is not None and proc.poll() is not None and proc.stderr:
                    err_msg = proc.stderr.read().strip()
            except Exception:
                pass
            if proc is not None:
                self._teardown_raw(proc)
            raise RuntimeError(f"Échec démarrage namespace PID ({key}): {err_msg or exc}") from exc
        finally:
            parent_sock.close()

        reaper_host_pid: int | None = None
        for cmsg_lvl, cmsg_type, cmsg_data in ancdata:
            if cmsg_lvl == socket.SOL_SOCKET and cmsg_type == scm_credentials and len(cmsg_data) >= ucred_struct.size:
                reaper_host_pid = ucred_struct.unpack(cmsg_data[: ucred_struct.size])[0]
                break

        ns_isolated = False
        if reaper_host_pid is not None and reaper_host_pid > 1:
            try:
                ns_isolated = (
                    os.readlink(f"/proc/{reaper_host_pid}/ns/pid") != os.readlink("/proc/self/ns/pid")
                    and os.readlink(f"/proc/{reaper_host_pid}/ns/mnt") != os.readlink("/proc/self/ns/mnt")
                )
            except OSError:
                ns_isolated = False

        if data != b"READY" or reaper_host_pid is None or reaper_host_pid <= 1 or not ns_isolated:
            err_msg = ""
            try:
                if proc.poll() is not None and proc.stderr:
                    err_msg = proc.stderr.read().strip()
            except Exception:
                pass
            self._teardown_raw(proc)
            raise RuntimeError(
                f"Échec validation namespace PID ({key}): {err_msg or f'data={data!r} pid={reaper_host_pid}'}"
            )

        return _ChatPidNamespace(
            key=key,
            user_id=safe_uid,
            chat_id=safe_cid,
            proc=proc,
            reaper_host_pid=reaper_host_pid,
        )

    def acquire(self, safe_uid: str, safe_cid: str) -> _ChatPidNamespace | None:
        if not self._is_supported_runtime():
            return None
        norm_uid = _sanitize_id(safe_uid)
        norm_cid = _sanitize_id(safe_cid, default="general")
        key = f"{norm_uid}_{norm_cid}"
        with self._lock:
            existing = self._namespaces.get(key)
            if existing is not None and existing.is_healthy():
                existing.in_flight += 1
                existing.last_used_at = time.time()
                return existing
            stale = self._namespaces.pop(key, None) if existing is not None else None

        if stale is not None:
            self._teardown_raw(stale.proc)

        try:
            new_ns = self._spawn_chat_namespace(key, norm_uid, norm_cid)
        except Exception as exc:
            logger.warning(f"Fallback hors namespace PID pour {key}: {exc}")
            return None

        loser: _ChatPidNamespace | None = None
        with self._lock:
            winner = self._namespaces.get(key)
            if winner is not None and winner.is_healthy():
                winner.in_flight += 1
                winner.last_used_at = time.time()
                loser = new_ns
            else:
                loser = self._namespaces.pop(key, None)
                new_ns.in_flight = 1
                new_ns.last_used_at = time.time()
                self._namespaces[key] = new_ns
                winner = new_ns

        if loser is not None:
            self._teardown_raw(loser.proc)
        return winner

    def release_in_flight(self, chat_ns: _ChatPidNamespace | None) -> None:
        if chat_ns is None:
            return
        with self._lock:
            chat_ns.in_flight = max(0, chat_ns.in_flight - 1)
            chat_ns.last_used_at = time.time()

    def wrap_bwrap_cmd(self, chat_ns: _ChatPidNamespace | None, bwrap_cmd: list[str]) -> list[str]:
        if chat_ns is None:
            return bwrap_cmd
        return [
            "nsenter",
            f"--mount=/proc/{chat_ns.reaper_host_pid}/ns/mnt",
            f"--pid=/proc/{chat_ns.reaper_host_pid}/ns/pid",
            "--",
            *bwrap_cmd,
        ]

    def _has_active_chat_work(self, norm_uid: str, norm_cid: str) -> bool:
        with TERMINAL_MANAGER._lock:
            for sess in TERMINAL_MANAGER._sessions.values():
                if (
                    sess.is_alive()
                    and _sanitize_id(sess.user_id) == norm_uid
                    and _sanitize_id(sess.chat_id, default="general") == norm_cid
                ):
                    return True
        with _JOBS_LOCK:
            for job in _JOBS_REGISTRY.values():
                if (
                    job.get("state") == "running"
                    and _sanitize_id(job.get("user_id")) == norm_uid
                    and _sanitize_id(job.get("chat_id"), default="general") == norm_cid
                ):
                    return True
        return False

    def prune_idle_namespaces(self) -> int:
        with self._lock:
            snapshots = list(self._namespaces.items())
        if not snapshots:
            return 0
        now = time.time()
        candidates: list[tuple[str, _ChatPidNamespace]] = []
        for key, ns in snapshots:
            if ns.in_flight > 0:
                continue
            if ns.is_healthy() and (now - ns.last_used_at) < _CHAT_NS_IDLE_GRACE_SEC:
                continue
            if not self._has_active_chat_work(ns.user_id, ns.chat_id):
                candidates.append((key, ns))
        if not candidates:
            return 0
        to_teardown: list[_ChatPidNamespace] = []
        check_now = time.time()
        with self._lock:
            for key, ns in candidates:
                curr = self._namespaces.get(key)
                if (
                    curr is ns
                    and curr.in_flight == 0
                    and (not curr.is_healthy() or (check_now - curr.last_used_at) >= _CHAT_NS_IDLE_GRACE_SEC)
                ):
                    self._namespaces.pop(key, None)
                    to_teardown.append(curr)
        for ns in to_teardown:
            self._teardown_raw(ns.proc)
        return len(to_teardown)


CHAT_PID_NS_MANAGER = ChatPidNamespaceManager()


def _wrap_pty_setsid_cmd(inner_cmd: list[str], use_chat_ns: bool) -> list[str]:
    if use_chat_ns and shutil.which("setsid") is not None:
        return ["setsid", "-c", *inner_cmd]
    return inner_cmd


def _ensure_bwrap_identity_files() -> None:
    """Crée les fichiers passwd/group minimaux pour résoudre uid=65534 (nobody) dans bwrap."""
    if not os.path.exists(_BWRAP_PASSWD_PATH):
        with open(_BWRAP_PASSWD_PATH, "w", encoding="utf-8") as f:
            f.write("root:x:0:0:root:/root:/bin/bash\n")
            f.write("nobody:x:65534:65534:ECHO Sandbox:/sandbox:/bin/bash\n")
    if not os.path.exists(_BWRAP_GROUP_PATH):
        with open(_BWRAP_GROUP_PATH, "w", encoding="utf-8") as f:
            f.write("root:x:0:\n")
            f.write("nogroup:x:65534:\n")


_BPF_LD_W_ABS = 0x20
_BPF_JMP_JEQ_K = 0x15
_BPF_JMP_JSET_K = 0x45
_BPF_RET_K = 0x06
_SECCOMP_RET_KILL_PROCESS = 0x80000000
_SECCOMP_RET_ERRNO_EPERM = 0x00050001
_SECCOMP_RET_ERRNO_ENOSYS = 0x00050026
_SECCOMP_RET_ALLOW = 0x7FFF0000
_CLONE_NEW_MASK = 0x7E020000

_SECCOMP_ARCH_PROFILES: dict[str, tuple[int, int, int, tuple[int, ...]]] = {
    # (audit_arch, clone_nr, clone3_nr, blocked_eperm_nrs)
    "x86_64": (
        0xC000003E,
        56,
        435,
        (
            272, 308, 165, 166, 155, 161, 432, 430, 431, 433, 429, 428, 442,
            101, 310, 311, 321, 323, 298, 425, 426, 427, 250, 248, 249, 246,
            320, 175, 313, 176, 304, 303, 169, 167, 168, 103, 163, 179, 212, 312,
        ),
    ),
    "aarch64": (
        0xC00000B7,
        220,
        435,
        (
            97, 268, 40, 39, 41, 51, 432, 430, 431, 433, 429, 428, 442,
            117, 270, 271, 280, 282, 241, 425, 426, 427, 219, 217, 218, 104,
            294, 105, 273, 106, 265, 264, 142, 224, 225, 116, 89, 60, 18, 272,
        ),
    ),
}
_SECCOMP_ARCH_ALIASES = {"amd64": "x86_64", "arm64": "aarch64"}


def _build_bwrap_seccomp_bpf(arch: str | None = None) -> bytes | None:
    """Compile le filtre cBPF seccomp SSOT pour restreindre les syscalls dans bubblewrap."""
    if os.environ.get("ECHO_BWRAP_SECCOMP", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    raw_arch = (arch or platform.machine() or "").strip().lower()
    norm_arch = _SECCOMP_ARCH_ALIASES.get(raw_arch, raw_arch)
    if norm_arch not in _SECCOMP_ARCH_PROFILES:
        return None

    audit_arch, clone_nr, clone3_nr, blocked_eperm = _SECCOMP_ARCH_PROFILES[norm_arch]
    n_blocked = len(blocked_eperm)
    idx_clone = 4 + n_blocked + 1
    idx_allow = idx_clone + 3
    idx_eperm = idx_allow + 1
    idx_enosys = idx_allow + 2

    if idx_eperm - 4 - 1 > 255 or idx_enosys - (4 + n_blocked) - 1 > 255:
        raise ValueError("Déplacement de saut cBPF supérieur à 255")

    insns: list[tuple[int, int, int, int]] = [
        (_BPF_LD_W_ABS, 0, 0, 4),
        (_BPF_JMP_JEQ_K, 1, 0, audit_arch),
        (_BPF_RET_K, 0, 0, _SECCOMP_RET_KILL_PROCESS),
        (_BPF_LD_W_ABS, 0, 0, 0),
    ]
    for i, nr in enumerate(blocked_eperm):
        cur = 4 + i
        insns.append((_BPF_JMP_JEQ_K, idx_eperm - cur - 1, 0, nr))
    cur_clone3 = 4 + n_blocked
    insns.append((_BPF_JMP_JEQ_K, idx_enosys - cur_clone3 - 1, 0, clone3_nr))
    insns.extend([
        (_BPF_JMP_JEQ_K, 0, 2, clone_nr),
        (_BPF_LD_W_ABS, 0, 0, 16),
        (_BPF_JMP_JSET_K, 1, 0, _CLONE_NEW_MASK),
        (_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW),
        (_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO_EPERM),
        (_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO_ENOSYS),
    ])
    return b"".join(struct.pack("HBBI", *ins) for ins in insns)


def _open_bwrap_seccomp_fd() -> int | None:
    """Charge le bytecode cBPF seccomp dans un pipe anonyme et retourne son fd de lecture."""
    if os.name == "nt":
        return None
    bpf = _build_bwrap_seccomp_bpf()
    if not bpf:
        return None
    r_fd, w_fd = os.pipe()
    try:
        view = memoryview(bpf)
        written = 0
        while written < len(view):
            written += os.write(w_fd, view[written:])
    except Exception as exc:
        try:
            os.close(r_fd)
        except OSError:
            pass
        logger.warning("Échec de préparation du filtre seccomp bwrap : %s", exc)
        return None
    finally:
        try:
            os.close(w_fd)
        except OSError:
            pass
    return r_fd


def _build_base_bwrap_cmd(
    safe_uid: str,
    safe_cid: str,
    sandbox_dir: str,
    sandbox_tmp: str,
    files_dir: str | None = None,
    global_files_dir: str | None = None,
    deps_dir: str | None = None,
    browserviews_dir: str | None = None,
    workdir_subpath: str = "",
    seccomp_fd: int | None = None,
) -> list[str]:
    """Construit la base immuable des arguments bubblewrap partagée entre batch et PTY."""
    _ensure_bwrap_identity_files()
    chdir_target = f"/sandbox/{workdir_subpath}" if workdir_subpath else "/sandbox"
    cmd = [
        "bwrap",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind", "/bin", "/bin",
        "--dev", "/dev",
        "--ro-bind", "/proc", "/proc",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", _BWRAP_PASSWD_PATH, "/etc/passwd",
        "--ro-bind-try", _BWRAP_GROUP_PATH, "/etc/group",
        "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
        "--ro-bind-try", "/etc/ssl/certs", "/etc/ssl/certs",
        "--ro-bind-try", "/etc/fonts", "/etc/fonts",
        "--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig",
        "--bind", sandbox_tmp, "/tmp",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup-try",
        "--die-with-parent",
        "--unshare-user", "--uid", "65534", "--gid", "65534",
        "--cap-drop", "ALL",
        "--bind", sandbox_dir, "/sandbox",
        "--ro-bind-try", "/app/echo_libs_sandbox", "/echo_libs_sandbox",
        "--chdir", chdir_target,
        "--setenv", "HOME", "/sandbox",
    ]
    if seccomp_fd is not None:
        cmd.extend(["--seccomp", str(seccomp_fd)])
    if files_dir:
        cmd.extend(["--ro-bind-try", files_dir, "/files"])
    if browserviews_dir:
        cmd.extend(["--ro-bind-try", browserviews_dir, "/browserviews"])
    if global_files_dir:
        cmd.extend(["--ro-bind-try", global_files_dir, global_files_dir])
    if sandbox_dir:
        codex_root = os.path.dirname(sandbox_dir)
        for ro_ws in ("main", "plans", "generated"):
            cmd.extend(["--ro-bind-try", os.path.join(codex_root, ro_ws), f"/{ro_ws}"])
    if deps_dir:
        cmd.extend(["--bind-try", deps_dir, "/.deps"])
    return cmd


_SANDBOX_EXTRA_BINS = "/.deps/python/bin:/.deps/node/.bin:/.deps/node/node_modules/.bin:/.deps/go/bin"


def _relax_tree_permissions(root_path: str) -> None:
    """Ouvre les droits (0o777 dossiers, 0o666/0o777 fichiers) pour interop worker/bwrap/webui."""
    if not root_path or not os.path.exists(root_path):
        return
    try:
        if os.path.isdir(root_path) and not os.path.islink(root_path):
            os.chmod(root_path, 0o777)
        for cur_root, dirs, files in os.walk(root_path):
            for d in dirs:
                dp = os.path.join(cur_root, d)
                if not os.path.islink(dp):
                    try:
                        os.chmod(dp, 0o777)
                    except OSError:
                        pass
            for fn in files:
                fp = os.path.join(cur_root, fn)
                if not os.path.islink(fp):
                    try:
                        st_mode = os.stat(fp).st_mode
                        os.chmod(fp, 0o777 if (st_mode & 0o111) else 0o666)
                    except OSError:
                        pass
    except OSError:
        pass


def _prepare_go_deps_dirs(deps_dir: str | None) -> dict[str, str]:
    """Prépare l'arborescence Go dans deps_dir (ou /tmp/.go) et retourne les variables d'env Go."""
    if deps_dir:
        for sub in ("go", "go/pkg/mod", "go/cache", "go/bin"):
            p = os.path.join(deps_dir, *sub.split("/"))
            os.makedirs(p, exist_ok=True)
            try:
                os.chmod(p, 0o777)
            except OSError:
                pass
        bwrap_go_root = "/.deps/go"
    else:
        bwrap_go_root = "/tmp/.go"
    return {
        "GOPATH": bwrap_go_root,
        "GOMODCACHE": f"{bwrap_go_root}/pkg/mod",
        "GOCACHE": f"{bwrap_go_root}/cache",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-modcacherw",
    }


def _build_go_bwrap_setenv(deps_dir: str | None) -> list[str]:
    """Retourne la séquence --setenv Go pour bwrap (batch et PTY)."""
    go_env = _prepare_go_deps_dirs(deps_dir)
    args: list[str] = []
    for k, v in go_env.items():
        args.extend(["--setenv", k, v])
    return args


def _find_go_mod_in_lineage(target_dir: str, sandbox_root: str) -> str | None:
    """Retourne le chemin du fichier go.mod trouvé entre target_dir et sandbox_root inclus."""
    cur = os.path.abspath(target_dir)
    root = os.path.abspath(sandbox_root)
    while True:
        candidate = os.path.join(cur, "go.mod")
        if os.path.isfile(candidate):
            return candidate
        if cur == root or not cur.startswith(root + os.sep):
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _has_go_mod_in_lineage(target_dir: str, sandbox_root: str) -> bool:
    """Vérifie si un fichier go.mod existe entre target_dir et sandbox_root inclus."""
    return _find_go_mod_in_lineage(target_dir, sandbox_root) is not None


_GO_ECHO_MONITOR_MODULE = "echo/echomonitor"
_GO_ECHO_MONITOR_SANDBOX_DIR = "/echo_libs_sandbox/go/echomonitor"
_GO_ECHO_MONITOR_IMPORT_RE = re.compile(r'["`]echo/echomonitor["`]')


def _script_imports_go_echomonitor(abs_file_path: str) -> bool:
    """Détecte si un script Go importe le module local echo/echomonitor hors commentaires."""
    try:
        with open(abs_file_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError:
        return False
    stripped = re.sub(r"/\*.*?\*/", "", content, flags=re.S)
    stripped = re.sub(r"(?m)//.*$", "", stripped)
    return _GO_ECHO_MONITOR_IMPORT_RE.search(stripped) is not None


def _ensure_go_echomonitor_mod(file_dir: str, sandbox_dir: str) -> None:
    """Prépare le symlink /echo_libs_sandbox et le require/replace go.mod pour echo/echomonitor."""
    # Côté conteneur hôte, /app/echo_libs_sandbox doit aussi être visible sur /echo_libs_sandbox pour go get.
    if os.path.isdir("/app/echo_libs_sandbox") and not os.path.exists("/echo_libs_sandbox"):
        try:
            os.symlink("/app/echo_libs_sandbox", "/echo_libs_sandbox")
        except OSError:
            pass

    existing = _find_go_mod_in_lineage(file_dir, sandbox_dir)
    if existing is None:
        mod_path = os.path.join(file_dir, "go.mod")
        content = (
            "module sandbox\n\n"
            "go 1.26\n\n"
            f"require {_GO_ECHO_MONITOR_MODULE} v0.0.0\n\n"
            f"replace {_GO_ECHO_MONITOR_MODULE} => {_GO_ECHO_MONITOR_SANDBOX_DIR}\n"
        )
        with open(mod_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        try:
            os.chmod(mod_path, 0o666)
        except OSError:
            pass
        return

    with open(existing, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    if re.search(r"(?m)^\s*replace\s+echo/echomonitor\b", content):
        return

    missing_lines: list[str] = []
    if not re.search(r"\becho/echomonitor\b", content):
        missing_lines.append(f"require {_GO_ECHO_MONITOR_MODULE} v0.0.0")
    missing_lines.append(f"replace {_GO_ECHO_MONITOR_MODULE} => {_GO_ECHO_MONITOR_SANDBOX_DIR}")

    base = content.rstrip("\r\n")
    updated = (f"{base}\n\n" if base else "") + "\n".join(missing_lines) + "\n"
    with open(existing, "w", encoding="utf-8", newline="\n") as f:
        f.write(updated)
    try:
        os.chmod(existing, 0o666)
    except OSError:
        pass


def _build_interactive_bwrap_cmd(
    safe_uid: str,
    safe_cid: str,
    sandbox_dir: str,
    deps_dir: str | None = None,
    use_chat_ns: bool = False,
    seccomp_fd: int | None = None,
) -> list[str]:
    """Construit la commande bwrap pour le shell interactif PTY XTerminal."""
    sandbox_tmp = os.path.join(sandbox_dir, ".tmp")
    os.makedirs(sandbox_tmp, exist_ok=True)

    files_dir = f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/files" if sandbox_dir else None
    browserviews_dir = f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/browserviews" if sandbox_dir else None
    global_files_dir = f"/app/backend/data/users/{safe_uid}/files" if sandbox_dir else None
    if deps_dir is None and sandbox_dir:
        deps_dir = f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/dependencies"

    cmd = _build_base_bwrap_cmd(
        safe_uid=safe_uid,
        safe_cid=safe_cid,
        sandbox_dir=sandbox_dir,
        sandbox_tmp=sandbox_tmp,
        files_dir=files_dir,
        global_files_dir=global_files_dir,
        deps_dir=deps_dir,
        browserviews_dir=browserviews_dir,
        seccomp_fd=seccomp_fd,
    )

    python_paths = ["/echo_libs_sandbox"] + (["/.deps/python"] if deps_dir else [])
    node_paths = (["/.deps/node/node_modules"] if deps_dir else []) + ["/echo_libs_sandbox", "/usr/lib/node_modules"]
    default_path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    extra_bins = _SANDBOX_EXTRA_BINS

    cmd.extend([
        "--setenv", "TERM", "xterm-256color",
        "--setenv", "PS1", "sandbox:\\w\\$ ",
        "--setenv", "PATH", f"{extra_bins}:{default_path}",
        "--setenv", "PYTHONPATH", ":".join(python_paths),
        "--setenv", "NODE_PATH", ":".join(node_paths),
        "--setenv", "ECHO_SESSION_USER", safe_uid,
        "--setenv", "ECHO_SESSION_CHAT", safe_cid,
        *_build_go_bwrap_setenv(deps_dir),
    ])

    shell_bin = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
    cmd.extend(_wrap_pty_setsid_cmd([shell_bin, "--norc", "-i"], use_chat_ns))
    return cmd


def _start_sandbox_job(
    safe_uid, safe_cid, run_id, file_path, dependencies,
    sandbox_dir, files_dir, global_files_dir, deps_dir,
    timeout_sec, max_output_length,
    browserviews_dir: str | None = None,
    background: bool = False,
    idle_ttl_sec: float = DEFAULT_BG_IDLE_TTL_SEC,
    max_lifetime_sec: float = DEFAULT_BG_MAX_LIFETIME_SEC,
    callback_token: str = "",
    sub_sid: str = "",
):
    if not sandbox_dir:
        return None, {"status": "critical_error", "error": "Espace d'exécution non défini."}

    os.makedirs(sandbox_dir, exist_ok=True)
    safe_sub_sid = _sanitize_id(sub_sid, default="") if sub_sid else ""
    if safe_sub_sid:
        os.makedirs(os.path.join(sandbox_dir, safe_sub_sid), exist_ok=True)
    sandbox_tmp = os.path.join(sandbox_dir, ".tmp")
    os.makedirs(sandbox_tmp, exist_ok=True)

    if deps_dir:
        os.makedirs(deps_dir, exist_ok=True)
        os.chmod(deps_dir, 0o777)

    abs_file_path = os.path.abspath(os.path.join(sandbox_dir, file_path))
    if not abs_file_path.startswith(os.path.abspath(sandbox_dir) + os.sep):
        return None, {"status": "error", "error": "Accès refusé : Le fichier cible est hors du workspace."}

    if not os.path.isfile(abs_file_path):
        return None, {"status": "error", "error": f"Fichier cible introuvable : {file_path}"}

    is_python = file_path.endswith(".py")
    is_node = file_path.endswith(".js")
    is_ts = file_path.endswith(".ts")
    is_go = file_path.endswith(".go")
    is_shell = file_path.endswith(".sh")
    if not (is_python or is_node or is_ts or is_go or is_shell):
        return None, {"status": "error", "error": "Extension non supportée. Seuls .py, .js, .ts, .go et .sh sont acceptés."}

    if is_python:
        lint_cmd = ["python", "-m", "py_compile", abs_file_path]
    elif is_node:
        lint_cmd = ["node", "-c", abs_file_path]
    elif is_ts:
        lint_cmd = ["esbuild", "--loader:.ts=ts", "--log-level=error", abs_file_path]
    elif is_go:
        lint_cmd = ["gofmt", "-e", abs_file_path]
    else:
        lint_cmd = ["/bin/bash", "-n", abs_file_path]

    try:
        if is_go or is_ts:
            lint_proc = subprocess.run(lint_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=10)
        else:
            lint_proc = subprocess.run(lint_cmd, capture_output=True, text=True, timeout=10)
        if lint_proc.returncode != 0:
            err_out = lint_proc.stderr or lint_proc.stdout or f"Code retour {lint_proc.returncode}"
            return None, {"status": "error", "error": f"Erreur de syntaxe (Pre-execution Linting) :\n{err_out}"}
    except subprocess.TimeoutExpired:
        return None, {"status": "error", "error": "Timeout lors de la vérification syntaxique."}

    if is_go and _script_imports_go_echomonitor(abs_file_path):
        _ensure_go_echomonitor_mod(os.path.dirname(abs_file_path), sandbox_dir)

    if dependencies and deps_dir:
        if is_shell:
            return None, {
                "status": "error",
                "error_code": "dependency_unsupported_for_shell",
                "error": "L'installation automatique de `dependencies` n'est pas supportée pour les scripts `.sh`.",
            }
        # Refuse les flags ou entrées vides pour bloquer toute injection d'option CLI
        for dep in dependencies:
            if not isinstance(dep, str) or not dep.strip() or dep.strip().startswith("-"):
                return None, {
                    "status": "error",
                    "error_code": "dependency_install_failed",
                    "error": f"Dépendance invalide refusée : {dep!r}",
                }

        def _run_dep_cmd(cmd: list[str], **kwargs: Any) -> dict[str, Any] | None:
            try:
                dep_proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=DEPS_INSTALL_TIMEOUT_SEC,
                    **kwargs,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                tail = str(exc)[-1500:]
                return {
                    "status": "error",
                    "error_code": "dependency_install_failed",
                    "error": f"Échec d'installation des dépendances {dependencies} :\n{tail}",
                }
            if dep_proc.returncode != 0:
                raw_out = dep_proc.stderr if dep_proc.stderr else (dep_proc.stdout or f"Code retour {dep_proc.returncode}")
                tail = raw_out[-1500:]
                return {
                    "status": "error",
                    "error_code": "dependency_install_failed",
                    "error": f"Échec d'installation des dépendances {dependencies} :\n{tail}",
                }
            return None

        with _get_session_deps_lock(safe_uid, safe_cid):
            if is_python:
                python_deps_dir = os.path.join(deps_dir, "python")
                os.makedirs(python_deps_dir, exist_ok=True)
                os.chmod(python_deps_dir, 0o777)
                install_cmd = [
                    "python", "-m", "pip", "install",
                    "--no-input", "--disable-pip-version-check", "--upgrade",
                    "--target", python_deps_dir,
                    "--",
                ] + dependencies
                dep_err = _run_dep_cmd(install_cmd)
                if dep_err is not None:
                    return None, dep_err
            elif is_node or is_ts:
                node_deps_dir = os.path.join(deps_dir, "node")
                os.makedirs(node_deps_dir, exist_ok=True)
                os.chmod(node_deps_dir, 0o777)
                install_cmd = [
                    "npm", "install", "--no-audit", "--no-fund",
                    "--prefix", node_deps_dir,
                    "--",
                ] + dependencies
                dep_err = _run_dep_cmd(install_cmd)
                if dep_err is not None:
                    return None, dep_err
            elif is_go:
                _prepare_go_deps_dirs(deps_dir)
                host_go_root = os.path.join(deps_dir, "go")
                go_host_env = {
                    **os.environ,
                    "GOPATH": host_go_root,
                    "GOMODCACHE": os.path.join(host_go_root, "pkg", "mod"),
                    "GOCACHE": os.path.join(host_go_root, "cache"),
                    "GOTOOLCHAIN": "local",
                    "GOFLAGS": "-modcacherw",
                }
                file_dir = os.path.dirname(abs_file_path)
                try:
                    if not _has_go_mod_in_lineage(file_dir, sandbox_dir):
                        dep_err = _run_dep_cmd(["go", "mod", "init", "sandbox"], cwd=file_dir, env=go_host_env)
                        if dep_err is not None:
                            return None, dep_err
                    dep_err = _run_dep_cmd(["go", "get", "--"] + dependencies, cwd=file_dir, env=go_host_env)
                    if dep_err is not None:
                        return None, dep_err
                finally:
                    _relax_tree_permissions(host_go_root)
                    for mod_name in ("go.mod", "go.sum"):
                        mod_path = os.path.join(file_dir, mod_name)
                        if os.path.isfile(mod_path) and not os.path.islink(mod_path):
                            try:
                                os.chmod(mod_path, 0o666)
                            except OSError:
                                pass

    hub = CanvasRunHub(
        run_id,
        user_id=safe_uid,
        chat_id=safe_cid,
        is_background=background,
        callback_token=callback_token,
    )
    hub.start()

    chat_ns = CHAT_PID_NS_MANAGER.acquire(safe_uid, safe_cid)
    quota_error_resp = None
    seccomp_fd: int | None = None
    try:
        seccomp_fd = _open_bwrap_seccomp_fd()
        bwrap_cmd = _build_base_bwrap_cmd(
            safe_uid=safe_uid,
            safe_cid=safe_cid,
            sandbox_dir=sandbox_dir,
            sandbox_tmp=sandbox_tmp,
            files_dir=files_dir,
            global_files_dir=global_files_dir,
            deps_dir=deps_dir,
            browserviews_dir=browserviews_dir,
            workdir_subpath=safe_sub_sid,
            seccomp_fd=seccomp_fd,
        )
        if hub.is_unix_sock and hub.sock_path:
            bwrap_cmd.extend([
                "--dir", "/run",
                "--bind", hub.sock_path, "/run/echo_ipc.sock",
                "--dir", "/run/echo_app",
                "--bind", hub.app_sock_dir, "/run/echo_app",
            ])
        default_path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
        extra_bins = _SANDBOX_EXTRA_BINS
        python_paths = ["/echo_libs_sandbox"] + (["/.deps/python"] if deps_dir else [])
        node_paths = (
            (["/.deps/node/node_modules"] if deps_dir else []) + ["/echo_libs_sandbox", "/usr/lib/node_modules"]
        )
        bwrap_cmd.extend([
            "--setenv", "PYTHONUNBUFFERED", "1",
            "--setenv", "PATH", f"{extra_bins}:{default_path}",
            "--setenv", "PYTHONPATH", ":".join(python_paths),
            "--setenv", "NODE_PATH", ":".join(node_paths),
            "--setenv", "ECHO_RUN_ID", str(run_id),
            "--setenv", "ECHO_IPC_SOCK", hub.sandbox_sock_env,
            "--setenv", "ECHO_APP_UDS", "/run/echo_app/http.sock",
            "--setenv", "ECHO_APP_PORT", str(hub.allocated_port),
            *_build_go_bwrap_setenv(deps_dir),
        ])

        if is_python:
            bwrap_cmd.extend(["python", f"/sandbox/{file_path}"])
        elif is_node or is_ts:
            bwrap_cmd.extend([
                "tsx" if is_ts else "node",
                f"/sandbox/{file_path}",
            ])
        elif is_go:
            rel_norm = file_path.replace("\\", "/").lstrip("/")
            rel_dir = posixpath.dirname(rel_norm)
            target_go_dir = f"/sandbox/{rel_dir}" if rel_dir else "/sandbox"
            base_name = posixpath.basename(rel_norm)
            has_mod = _has_go_mod_in_lineage(os.path.dirname(abs_file_path), sandbox_dir)
            go_cmd = ["go", "-C", target_go_dir, "run"]
            if has_mod:
                go_cmd.append("-mod=mod")
            go_cmd.append(f"./{base_name}")
            bwrap_cmd.extend(go_cmd)
        else:
            bwrap_cmd.extend(["/bin/bash", f"/sandbox/{file_path}"])

        with _JOBS_LOCK:
            _prune_finished_jobs_unlocked(safe_uid, safe_cid)
            prefix = f"{safe_uid}:{safe_cid}:"
            active_chat = sum(1 for k, j in _JOBS_REGISTRY.items() if k.startswith(prefix) and j["state"] == "running")
            active_global = sum(1 for j in _JOBS_REGISTRY.values() if j["state"] == "running")
            if active_chat >= MAX_CONCURRENT_JOBS_PER_CHAT:
                hub.mark_job_finished("error", None)
                quota_error_resp = {
                    "status": "error",
                    "error": f"Quota dépassé : {active_chat}/{MAX_CONCURRENT_JOBS_PER_CHAT} processus actifs session.",
                }
            elif active_global >= MAX_CONCURRENT_JOBS_GLOBAL:
                hub.mark_job_finished("error", None)
                quota_error_resp = {
                    "status": "error",
                    "error": f"Quota global dépassé : {active_global}/{MAX_CONCURRENT_JOBS_GLOBAL} processus actifs.",
                }
            else:
                launch_cmd = CHAT_PID_NS_MANAGER.wrap_bwrap_cmd(chat_ns, bwrap_cmd)
                proc = _spawn_on_immortal_thread(
                    lambda: subprocess.Popen(
                        launch_cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        bufsize=1,
                        start_new_session=True,
                        **({"pass_fds": (seccomp_fd,)} if seccomp_fd is not None else {}),
                    )
                )
                hub.job_pgid = proc.pid
                job_lock = threading.Lock()
                stdout_buf, stderr_buf = [], []
                out_sz, err_sz = [0], [0]
                t_out = threading.Thread(
                    target=_stream_reader,
                    args=(proc.stdout, stdout_buf, out_sz, job_lock, max_output_length, True),
                    daemon=True,
                )
                t_err = threading.Thread(
                    target=_stream_reader,
                    args=(proc.stderr, stderr_buf, err_sz, job_lock, max_output_length, False),
                    daemon=True,
                )
                t_out.start()
                t_err.start()

                job = {
                    "run_id": run_id,
                    "user_id": safe_uid,
                    "chat_id": safe_cid,
                    "file_path": file_path,
                    "pid": proc.pid,
                    "proc": proc,
                    "state": "running",
                    "started_at": time.time(),
                    "ended_at": None,
                    "timeout_sec": timeout_sec,
                    "background": bool(background),
                    "callback_token": str(callback_token or "").strip(),
                    "idle_ttl_sec": max(30.0, float(idle_ttl_sec)),
                    "max_lifetime_sec": max(60.0, float(max_lifetime_sec)),
                    "last_activity_at": time.time(),
                    "exit_code": None,
                    "error_msg": "",
                    "stdout_buf": stdout_buf,
                    "stderr_buf": stderr_buf,
                    "canvas_hub": hub,
                    "sandbox_dir": sandbox_dir,
                    "lock": job_lock,
                    "done_event": threading.Event(),
                    "t_out": t_out,
                    "t_err": t_err,
                }
                hub.attach_job(job)
                _JOBS_REGISTRY[f"{safe_uid}:{safe_cid}:{run_id}"] = job
    finally:
        if seccomp_fd is not None:
            try:
                os.close(seccomp_fd)
            except OSError:
                pass
        CHAT_PID_NS_MANAGER.release_in_flight(chat_ns)

    if quota_error_resp is not None:
        CHAT_PID_NS_MANAGER.prune_idle_namespaces()
        return None, quota_error_resp

    watcher = threading.Thread(target=_job_lifecycle_watcher, args=(job,), daemon=True)
    watcher.start()
    return job, None


# ================================================================================
# GESTIONNAIRE DE SESSIONS PTY INTERACTIVES (XTerminal.svelte & manage_terminal)
# ================================================================================

class TerminalSession:
    def __init__(
        self,
        session_id: str,
        user_id: str,
        chat_id: str,
        sandbox_dir: str,
        mode: str = "local",
        name: str = "Terminal",
        account_id: str = "",
        agent_locked: bool | None = None,
        ssh_config: dict | None = None,
    ):
        norm_mode = str(mode or "local").strip().lower()
        if norm_mode != "local":
            raise ValueError("Le worker coding gère uniquement mode='local' ; utiliser echo-client pour mode='ssh'.")
        self.id = session_id
        self.user_id = user_id
        self.chat_id = chat_id
        self.sandbox_dir = sandbox_dir
        self.mode = "local"
        self.account_id = ""
        self.name = str(name or "").strip() or "Terminal"
        self.target = "local:/sandbox"
        self.agent_locked = bool(agent_locked) if agent_locked is not None else False

        self.created_at = time.time()
        self.last_activity_at = self.created_at
        self.cursor = 0
        self.max_buffer = TERMINAL_MAX_BUFFER_BYTES
        self.buffer = bytearray()
        self.truncated = False
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.exec_in_progress = False
        self.alive = True
        self.is_pty = False
        self._use_chat_ns = False
        self.master_fd = None
        self.proc = None
        self.cols = 80
        self.rows = 24

        try:
            self._start()
        except Exception:
            self.terminate()
            raise

    def _spawn_session_process(
        self,
        cmd: list[str],
        use_pty: bool,
        slave_fd: int | None = None,
        env: dict | None = None,
        pass_fds: tuple[int, ...] = (),
    ):
        """Lance le sous-processus PTY ou pipe (point d'extension testable)."""
        if use_pty and slave_fd is not None:
            import fcntl
            import termios

            def _attach_ctty():
                os.setsid()
                if not (self._use_chat_ns and shutil.which("setsid") is not None):
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            return _spawn_on_immortal_thread(
                lambda: subprocess.Popen(
                    cmd,
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    preexec_fn=_attach_ctty,
                    close_fds=True,
                    **({"pass_fds": pass_fds} if pass_fds else {}),
                )
            )

        return _spawn_on_immortal_thread(
            lambda: subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=self.sandbox_dir if os.path.isdir(self.sandbox_dir) else None,
                env=env,
                bufsize=0,
            )
        )

    def _start(self):
        has_bwrap = shutil.which("bwrap") is not None
        has_pty = False
        try:
            import pty
            has_pty = hasattr(pty, "openpty") and hasattr(os, "fork")
        except ImportError:
            has_pty = False

        if has_bwrap and has_pty:
            import fcntl
            import pty
            import struct
            import termios

            master_fd, slave_fd = pty.openpty()
            self.master_fd = master_fd
            self.is_pty = True
            try:
                fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))
            except Exception:
                pass

            flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
            fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

            chat_ns = CHAT_PID_NS_MANAGER.acquire(self.user_id, self.chat_id)
            seccomp_fd: int | None = None
            try:
                self._use_chat_ns = chat_ns is not None
                seccomp_fd = _open_bwrap_seccomp_fd()
                cmd = _build_interactive_bwrap_cmd(
                    self.user_id,
                    self.chat_id,
                    self.sandbox_dir,
                    use_chat_ns=self._use_chat_ns,
                    seccomp_fd=seccomp_fd,
                )

                cmd = CHAT_PID_NS_MANAGER.wrap_bwrap_cmd(chat_ns, cmd)
                if seccomp_fd is not None:
                    self.proc = self._spawn_session_process(
                        cmd, use_pty=True, slave_fd=slave_fd, pass_fds=(seccomp_fd,)
                    )
                else:
                    self.proc = self._spawn_session_process(cmd, use_pty=True, slave_fd=slave_fd)
            finally:
                if seccomp_fd is not None:
                    try:
                        os.close(seccomp_fd)
                    except OSError:
                        pass
                CHAT_PID_NS_MANAGER.release_in_flight(chat_ns)
                os.close(slave_fd)
        else:
            # Fallback portable multi-plateforme (tests locaux .venv Windows ou hôte sans bwrap)
            if os.name == "nt":
                cmd = ["cmd.exe", "/q"]
            else:
                shell_bin = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
                cmd = [shell_bin, "-i"]

            self.proc = self._spawn_session_process(cmd, use_pty=False)

        self.reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self.reader_thread.start()
        if has_bwrap and has_pty and self.proc is not None:
            for _ in range(5):
                rc = self.proc.poll()
                if rc is not None:
                    break
                time.sleep(0.01)
            rc = self.proc.poll()
            if rc is not None:
                self.reader_thread.join(timeout=0.2)
                err_detail = self.read_clean_text(tail_lines=20).get("text", "").strip()
                raise RuntimeError(f"Échec immédiat au démarrage du terminal : {err_detail or f'code {rc}'}")

    def _reader_loop(self):
        try:
            if self.is_pty and self.master_fd is not None:
                import select
                while self.alive:
                    r, _, _ = select.select([self.master_fd], [], [], 0.1)
                    if r:
                        try:
                            chunk = os.read(self.master_fd, 4096)
                            if not chunk:
                                break
                            self._handle_output(chunk)
                        except OSError as e:
                            if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                                continue
                            if e.errno == errno.EIO and self.proc is not None and self.proc.poll() is None:
                                time.sleep(0.02)
                                continue
                            break
                    if self.proc.poll() is not None:
                        while True:
                            try:
                                chunk = os.read(self.master_fd, 4096)
                                if not chunk:
                                    break
                                self._handle_output(chunk)
                            except OSError as e:
                                if e.errno == errno.EINTR:
                                    continue
                                if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EIO):
                                    break
                                break
                        break
            else:
                while self.alive:
                    chunk = self.proc.stdout.read(512)
                    if not chunk:
                        break
                    self._handle_output(chunk)
        except Exception as e:
            logger.debug(f"Terminal reader loop ended: {e}")
        finally:
            with self.cond:
                self.alive = False
                self.cond.notify_all()

    def _handle_output(self, chunk: bytes):
        with self.cond:
            self.cursor += len(chunk)
            self.buffer.extend(chunk)
            if len(self.buffer) > self.max_buffer:
                self.buffer = self.buffer[-self.max_buffer:]
                self.truncated = True
            self.last_activity_at = time.time()
            self.cond.notify_all()

    def write_input(self, data: bytes | str):
        if not self.is_alive():
            return
        if isinstance(data, str):
            data = data.encode("utf-8")
        try:
            if self.is_pty and self.master_fd is not None:
                os.write(self.master_fd, data)
            elif self.proc and self.proc.stdin:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            self.last_activity_at = time.time()
        except Exception as e:
            logger.warning(f"Terminal write_input error: {e}")

    def resize(self, cols: int, rows: int):
        self.cols = cols
        self.rows = rows
        if self.is_pty and self.master_fd is not None:
            try:
                import fcntl
                import struct
                import termios
                fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            except Exception as e:
                logger.debug(f"Terminal resize failed: {e}")

    def is_alive(self) -> bool:
        return self.alive and self.proc is not None and self.proc.poll() is None

    def set_agent_locked(self, locked: bool):
        self.agent_locked = bool(locked)
        self.last_activity_at = time.time()

    def read_clean_text(self, tail_lines: int = TERMINAL_DEFAULT_READ_LINES, since_cursor: int = 0) -> dict:
        """Retourne le texte nettoyé (sans ANSI/CR) depuis since_cursor, borné à tail_lines."""
        tail_limit = max(1, min(int(tail_lines or TERMINAL_DEFAULT_READ_LINES), TERMINAL_MAX_READ_LINES))
        cursor_from = max(0, int(since_cursor or 0))
        with self.lock:
            buffered = bytes(self.buffer)
            curr_cursor = self.cursor
            is_trunc = self.truncated
            self.last_activity_at = time.time()

        if cursor_from > 0 and curr_cursor >= cursor_from:
            delta = curr_cursor - cursor_from
            truncated_slice = delta > len(buffered)
            raw_bytes = buffered[-delta:] if delta > 0 else b""
        elif cursor_from > 0:
            truncated_slice = is_trunc
            raw_bytes = buffered
        else:
            truncated_slice = is_trunc
            raw_bytes = buffered

        decoded = raw_bytes.decode("utf-8", errors="replace")
        cleaned = strip_exec_sentinels(decoded)
        if cleaned:
            lines = cleaned.splitlines()
            if len(lines) > tail_limit:
                cleaned = "\n".join(lines[-tail_limit:])
                truncated_slice = True

        return {
            "text": cleaned,
            "cursor": curr_cursor,
            "truncated": truncated_slice,
            "total_buffered_bytes": len(buffered),
        }

    def to_dict(self) -> dict:
        with self.lock:
            curr_cursor = self.cursor
        return {
            "id": self.id,
            "chat_id": self.chat_id,
            "user_id": self.user_id,
            "name": self.name,
            "mode": self.mode,
            "account_id": self.account_id,
            "target": self.target,
            "alive": self.is_alive(),
            "agent_locked": self.agent_locked,
            "cursor": curr_cursor,
            "created_at": self.created_at,
            "last_activity_at": self.last_activity_at,
        }

    def terminate(self):
        with self.cond:
            self.alive = False
            self.cond.notify_all()
        if self.proc:
            _kill_process_group(self.proc)
        if self.master_fd is not None:
            try:
                os.close(self.master_fd)
            except Exception:
                pass
            self.master_fd = None
        CHAT_PID_NS_MANAGER.prune_idle_namespaces()


class TerminalQuotaExceededError(Exception):
    """Levée lorsque le quota maximal de sessions terminales actives est atteint."""


class TerminalSessionManager:
    def __init__(self):
        self._sessions: dict[str, TerminalSession] = {}
        self._lock = threading.Lock()

    def _allocate_session_name(
        self,
        safe_uid: str,
        safe_cid: str,
        raw_name: str,
    ) -> str:
        explicit = str(raw_name or "").strip()
        if explicit:
            return explicit
        base_name = "Terminal"
        existing_names = {
            s.name for s in self._sessions.values()
            if s.is_alive() and s.user_id == safe_uid and s.chat_id == safe_cid
        }
        if base_name not in existing_names:
            return base_name
        idx = 2
        while f"{base_name} #{idx}" in existing_names:
            idx += 1
        return f"{base_name} #{idx}"

    def create_session(
        self,
        user_id: str,
        chat_id: str,
        mode: str = "local",
        name: str = "",
        account_id: str = "",
        agent_locked: bool | None = None,
        ssh_config: dict | None = None,
    ) -> TerminalSession:
        norm_mode = str(mode or "local").strip().lower()
        if norm_mode != "local":
            raise ValueError("Le worker coding gère uniquement mode='local' ; utiliser echo-client pour mode='ssh'.")

        safe_uid = _sanitize_id(user_id)
        safe_cid = _sanitize_id(chat_id, default="")
        sandbox_dir = _get_sandbox_dir(safe_uid, safe_cid)
        if not sandbox_dir:
            sandbox_dir = os.path.join(tempfile.gettempdir(), "echo_terminals", safe_uid, safe_cid or "general")
        os.makedirs(sandbox_dir, exist_ok=True)

        quota_err_msg = None
        with self._lock:
            to_terminate = self._prune_sessions()
            alive_global = sum(1 for s in self._sessions.values() if s.is_alive())
            if alive_global >= TERMINAL_MAX_GLOBAL:
                quota_err_msg = f"Quota global atteint ({TERMINAL_MAX_GLOBAL} sessions terminales actives simultanées)."
            else:
                active_local_count = sum(
                    1
                    for s in self._sessions.values()
                    if s.is_alive() and s.user_id == safe_uid and s.chat_id == safe_cid and s.mode == "local"
                )
                if active_local_count >= TERMINAL_MAX_LOCAL_PER_CHAT:
                    quota_err_msg = (
                        f"Quota atteint : maximum {TERMINAL_MAX_LOCAL_PER_CHAT} terminaux locaux simultanés "
                        "par conversation. Réutiliser un terminal actif ou en fermer un."
                    )
            if quota_err_msg is None:
                resolved_name = self._allocate_session_name(
                    safe_uid=safe_uid,
                    safe_cid=safe_cid,
                    raw_name=name,
                )
        for dead_sess in to_terminate:
            dead_sess.terminate()
        if quota_err_msg is not None:
            raise TerminalQuotaExceededError(quota_err_msg)

        session_id = f"term_{uuid.uuid4().hex[:12]}"
        session = TerminalSession(
            session_id=session_id,
            user_id=safe_uid,
            chat_id=safe_cid,
            sandbox_dir=sandbox_dir,
            mode="local",
            name=resolved_name,
            agent_locked=agent_locked,
        )
        with self._lock:
            self._sessions[session_id] = session
        logger.info(
            f"🖥️ Terminal session CREATED | ID: {session_id} | Mode: local | "
            f"Name: {resolved_name} | User: {safe_uid} | Chat: {safe_cid}"
        )
        return session

    def get_session(self, session_id: str) -> TerminalSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def list_sessions(self, user_id: str = "", chat_id: str = "") -> list[dict]:
        safe_uid = _sanitize_id(user_id, default="") if user_id else ""
        safe_cid = _sanitize_id(chat_id, default="") if chat_id else ""
        with self._lock:
            to_terminate = self._prune_sessions()
            sessions = list(self._sessions.values())
        for dead_sess in to_terminate:
            dead_sess.terminate()

        items = []
        for s in sessions:
            if safe_uid and s.user_id != safe_uid:
                continue
            if safe_cid and s.chat_id != safe_cid:
                continue
            items.append(s.to_dict())
        items.sort(key=lambda item: item["created_at"])
        return items

    def terminate_session(self, session_id: str):
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session:
            session.terminate()
            logger.info(f"🛑 Terminal session TERMINATED | ID: {session_id}")

    def _prune_sessions(self) -> list[TerminalSession]:
        """Élagage des sessions mortes (>TERMINAL_DEAD_RETENTION_SEC) ou inactives au-delà du TTL local (appelé sous lock)."""
        now = time.time()
        to_del: list[str] = []
        for sid, s in self._sessions.items():
            if s.exec_in_progress:
                continue
            if not s.is_alive() and (now - s.created_at > TERMINAL_DEAD_RETENTION_SEC):
                to_del.append(sid)
            elif (now - s.last_activity_at) > TERMINAL_LOCAL_IDLE_TTL_SEC:
                to_del.append(sid)
        removed: list[TerminalSession] = []
        for sid in to_del:
            sess = self._sessions.pop(sid, None)
            if sess is not None:
                removed.append(sess)
        return removed


TERMINAL_MANAGER = TerminalSessionManager()


# ================================================================================
# ROUTES FLASK REST EXISTANTES & TERMINAL
# ================================================================================

def _lookup_job(safe_uid: str, safe_cid: str, run_id: str = "", prune: bool = False):
    """Recherche centralisée d'un job par (user_id, chat_id, run_id) ou liste des jobs de la session si run_id vide."""
    with _JOBS_LOCK:
        if prune and safe_uid and safe_cid:
            _prune_finished_jobs_unlocked(safe_uid, safe_cid)
        if not run_id:
            prefix = f"{safe_uid}:{safe_cid}:"
            return [j for k, j in _JOBS_REGISTRY.items() if k.startswith(prefix)]
        if safe_uid and safe_cid:
            return _JOBS_REGISTRY.get(f"{safe_uid}:{safe_cid}:{run_id}")
        for candidate in _JOBS_REGISTRY.values():
            if candidate["run_id"] != run_id:
                continue
            if safe_uid and candidate["user_id"] != safe_uid:
                continue
            if safe_cid and candidate["chat_id"] != safe_cid:
                continue
            return candidate
    return None


@app.route('/execute', methods=['POST'])
def execute_code():
    data = request.json or {}
    file_path = data.get('file_path', '')
    dependencies = data.get('dependencies') or []
    callback_token = str(data.get("callback_token") or "").strip()
    timeout = int(data.get('timeout', 30))
    max_output_length = int(
        data.get('max_output_length', ECHO_MAX_TOOL_TEXT_OUTPUT_CHARS)
    )
    background = bool(data.get('background', False))
    try:
        idle_ttl_sec = float(data.get('idle_ttl_sec', DEFAULT_BG_IDLE_TTL_SEC))
    except (TypeError, ValueError):
        idle_ttl_sec = DEFAULT_BG_IDLE_TTL_SEC
    try:
        max_lifetime_sec = float(data.get('max_lifetime_sec', DEFAULT_BG_MAX_LIFETIME_SEC))
    except (TypeError, ValueError):
        max_lifetime_sec = DEFAULT_BG_MAX_LIFETIME_SEC
    run_id = _sanitize_id(data.get('run_id') or f"run_{uuid.uuid4().hex[:8]}")
    safe_uid = _sanitize_id(data.get('user_id', 'system'))
    safe_cid = _sanitize_id(data.get('chat_id'), default="")
    raw_sub_sid = data.get("sub_sid")
    safe_sub_sid = _sanitize_id(raw_sub_sid, default="") if raw_sub_sid else ""

    logger.info(
        f"🚀 Execution START | User: {safe_uid} | Chat: {safe_cid} | "
        f"Run: {run_id} | File: {file_path} | Bg: {background} | Timeout: {timeout}s"
    )

    sandbox_dir = _get_sandbox_dir(safe_uid, safe_cid)
    files_dir = f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/files" if sandbox_dir else None
    browserviews_dir = f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/browserviews" if sandbox_dir else None
    global_files_dir = f"/app/backend/data/users/{safe_uid}/files" if sandbox_dir else None
    deps_dir = f"/app/backend/data/users/{safe_uid}/chats/{safe_cid}/dependencies" if sandbox_dir else None

    job, err = _start_sandbox_job(
        safe_uid, safe_cid, run_id, file_path, dependencies,
        sandbox_dir, files_dir, global_files_dir, deps_dir,
        timeout, max_output_length,
        browserviews_dir=browserviews_dir,
        background=background,
        idle_ttl_sec=idle_ttl_sec,
        max_lifetime_sec=max_lifetime_sec,
        callback_token=callback_token,
        sub_sid=safe_sub_sid,
    )
    if err is not None:
        err["run_id"] = run_id
        return jsonify(err)

    if background:
        job["done_event"].wait(timeout=0.4)
        res = _build_job_response(job)
        logger.info(f"⚡ Execution BACKGROUND | Run: {run_id} | State: {res.get('state')}")
        return jsonify(res)

    finished = job["done_event"].wait(timeout=timeout + 5.0)
    if not finished:
        _kill_process_group(job["proc"])
        job["done_event"].wait(timeout=2.0)

    res = _build_job_response(job)
    logger.info(f"✅ Execution END | Run: {run_id} | Status: {res.get('status')}")
    return jsonify(res)


@app.route('/status', methods=['GET'])
def status_sandbox():
    safe_uid = _sanitize_id(request.args.get('user_id', 'system'))
    safe_cid = _sanitize_id(request.args.get('chat_id'), default="")
    run_id = _sanitize_id(request.args.get('run_id'), default="")
    try:
        wait_sec = max(0.0, min(float(request.args.get('wait_sec', 0)), 60.0))
        stdout_offset = max(0, int(request.args.get('stdout_offset', 0)))
        stderr_offset = max(0, int(request.args.get('stderr_offset', 0)))
    except ValueError:
        wait_sec, stdout_offset, stderr_offset = 0.0, 0, 0

    if not run_id:
        jobs = _lookup_job(safe_uid, safe_cid, "", prune=True)
        jobs_summary = []
        for j in jobs:
            with j["lock"]:
                jobs_summary.append({
                    "run_id": j["run_id"],
                    "file_path": j["file_path"],
                    "pid": j["pid"],
                    "state": j["state"],
                    "exit_code": j["exit_code"],
                    "elapsed_sec": round((j["ended_at"] or time.time()) - j["started_at"], 2),
                    "stdout_len": sum(len(s) for s in j["stdout_buf"]),
                    "stderr_len": sum(len(s) for s in j["stderr_buf"]),
                })
        return jsonify({"status": "ok", "jobs": jobs_summary})
    job = _lookup_job(safe_uid, safe_cid, run_id, prune=True)

    if not job:
        return jsonify({"status": "not_found", "run_id": run_id})

    if wait_sec > 0 and job["state"] == "running":
        job["done_event"].wait(timeout=wait_sec)

    with job["lock"]:
        full_out = "".join(job["stdout_buf"])
        full_err = "".join(job["stderr_buf"])
        state = job["state"]
        rc = job["exit_code"]
        err_msg = job.get("error_msg") or ""

    return jsonify({
        "status": "ok",
        "run_id": job["run_id"],
        "file_path": job["file_path"],
        "pid": job["pid"],
        "state": state,
        "exit_code": rc,
        "elapsed_sec": round((job["ended_at"] or time.time()) - job["started_at"], 2),
        "stdout_chunk": full_out[stdout_offset:],
        "stderr_chunk": full_err[stderr_offset:],
        "stdout_offset": len(full_out),
        "stderr_offset": len(full_err),
        "error": err_msg,
    })


@app.route('/kill', methods=['POST'])
def kill_sandbox():
    data = request.json or {}
    safe_uid = _sanitize_id(data.get('user_id', 'system'))
    safe_cid = _sanitize_id(data.get('chat_id'), default="")
    run_id = _sanitize_id(data.get('run_id'), default="")
    prefix = f"{safe_uid}:{safe_cid}:"

    with _JOBS_LOCK:
        if run_id:
            target = _JOBS_REGISTRY.get(f"{prefix}{run_id}")
            jobs_to_kill = [target] if target else []
        else:
            jobs_to_kill = [j for k, j in _JOBS_REGISTRY.items() if k.startswith(prefix) and j["state"] == "running"]

    killed_pids = []
    killed_runs = []
    for j in jobs_to_kill:
        with j["lock"]:
            was_running = (j["state"] == "running")
            if was_running:
                j["state"] = "killed"
                j["error_msg"] = "Execution aborted by UI or User."
        if was_running:
            _kill_process_group(j["proc"])
            j["done_event"].wait(timeout=2.0)
            killed_pids.append(j["pid"])
            killed_runs.append(j["run_id"])
        hub = j.get("canvas_hub")
        if hub is not None:
            hub.mark_job_finished(j["state"], j["exit_code"])

    if killed_pids:
        return jsonify({"status": "killed", "pid": killed_pids[0], "pids": killed_pids, "run_ids": killed_runs})
    return jsonify({"status": "not_found"})


@app.route('/wait_ready', methods=['GET'])
def wait_ready():
    safe_uid = _sanitize_id(request.args.get('user_id', 'system'))
    safe_cid = _sanitize_id(request.args.get('chat_id'), default="")
    safe_rid = _sanitize_id(request.args.get('run_id'), default="")
    try:
        wait_sec = max(
            0.0,
            min(
                float(request.args.get('timeout', ECHO_CANVAS_READY_TIMEOUT_SEC)),
                max(15.0, ECHO_CANVAS_READY_TIMEOUT_SEC),
            ),
        )
    except (TypeError, ValueError):
        wait_sec = ECHO_CANVAS_READY_TIMEOUT_SEC

    job = _lookup_job(safe_uid, safe_cid, safe_rid) if safe_rid else None

    if job is None:
        return jsonify({
            "status": "not_found",
            "job_state": "not_found",
            "exit_code": None,
            "alive": False,
            "ui_ready": False,
            "canvas_frames": [],
        })

    hub = job.get("canvas_hub")
    with job["lock"]:
        is_running = (job["state"] == "running")
    if is_running and hub is not None and wait_sec > 0.0:
        hub.ready_or_display_event.wait(timeout=wait_sec)

    with job["lock"]:
        job_state = job["state"]
        exit_code = job["exit_code"]

    frames = hub.get_frames_list() if hub is not None else []
    return jsonify({
        "status": "ok",
        "job_state": job_state,
        "exit_code": exit_code,
        "alive": job_state == "running",
        "ui_ready": bool(frames),
        "canvas_frames": frames,
    })


@app.route('/canvas_signal', methods=['POST'])
def canvas_signal():
    data = request.get_json(silent=True) or {}
    safe_uid = _sanitize_id(data.get('user_id', 'system'))
    safe_cid = _sanitize_id(data.get('chat_id'), default="")
    safe_rid = _sanitize_id(data.get('run_id'), default="")
    raw_closed = data.get('window_closed')
    try:
        grace = max(0.0, float(data.get('grace_sec', 3.0)))
    except (TypeError, ValueError):
        grace = 3.0

    job = _lookup_job(safe_uid, safe_cid, safe_rid) if safe_rid else None

    if job is None:
        return jsonify({"status": "not_found", "run_id": safe_rid})

    hub = job.get("canvas_hub")
    if hub is not None:
        with job["lock"]:
            job["last_activity_at"] = time.time()

        if raw_closed:
            wids = [raw_closed] if isinstance(raw_closed, str) else [str(w) for w in raw_closed if w]
            if wids:
                hub.close_windows(wids)
                with hub.lock:
                    known_wids = set(hub.frames.keys())
                    all_closed = (len(known_wids) == 0) or known_wids.issubset(hub.closed_windows)
                if all_closed:
                    def _grace_killer(target_job, wait_grace):
                        target_job["done_event"].wait(timeout=min(3.0, wait_grace))
                        with target_job["lock"]:
                            still_running = (target_job["state"] == "running")
                            if still_running:
                                target_job["state"] = "killed"
                                target_job["error_msg"] = "Fenêtres Canvas fermées par l'utilisateur."
                        if still_running:
                            _kill_process_group(target_job["proc"])

                    threading.Thread(
                        target=_grace_killer,
                        args=(job, grace),
                        daemon=True,
                        name=f"canvas-grace-{safe_rid}",
                    ).start()

    return jsonify({"status": "ok"})


@app.route('/health')
def health():
    """Healthcheck pour Docker Compose (orchestration séquentielle)."""
    return jsonify({"status": "ready"})


@app.route('/api/config', methods=['GET'])
def terminal_config():
    """Configuration déclarative des fonctionnalités requise par Open WebUI."""
    return jsonify({
        "features": {
            "terminal": True,
            "files": False,
            "desktop": False,
            "browser": False,
        }
    })


@app.route('/openapi.json', methods=['GET'])
def openapi_spec():
    """Spécification OpenAPI minimale pour découverte et connexion Open WebUI."""
    return jsonify({
        "openapi": "3.1.0",
        "info": {
            "title": "ECHO Coding Sandbox Terminal",
            "version": "6.4.0.1",
        },
        "paths": {},
    })


_TERMINAL_SIGNAL_MAP = {
    "ctrl_a": "\x01", "ctrl_c": "\x03", "ctrl_d": "\x04", "ctrl_e": "\x05", "ctrl_l": "\x0c",
    "ctrl_r": "\x12", "ctrl_u": "\x15", "ctrl_z": "\x1a",
    "enter": "\r", "tab": "\t", "shift_tab": "\x1b[Z", "esc": "\x1b", "backspace": "\x7f",
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D",
    "home": "\x1b[H", "end": "\x1b[F", "page_up": "\x1b[5~", "page_down": "\x1b[6~",
    "delete": "\x1b[3~", "insert": "\x1b[2~",
}


def _build_terminal_locked_response(session: TerminalSession, message: str):
    return jsonify({
        "status": "error",
        "error_code": "terminal_locked",
        "session_id": session.id,
        "name": session.name,
        "agent_locked": True,
        "error": message,
    }), 423


@app.route('/api/terminals', methods=['GET'])
def list_terminals():
    """Liste les sessions terminales actives filtrées par user_id/chat_id."""
    user_id = request.args.get("user_id") or request.headers.get("X-User-Id") or ""
    chat_id = (
        request.args.get("chat_id")
        or request.headers.get("X-Session-Id")
        or request.headers.get("X-Terminal-Context-Id")
        or ""
    )
    items = TERMINAL_MANAGER.list_sessions(user_id=user_id, chat_id=chat_id)
    return jsonify({"items": items, "count": len(items)})


@app.route('/api/terminals', methods=['POST'])
def create_terminal():
    """Crée une session terminal interactive PTY locale (bwrap)."""
    req_json = request.get_json(silent=True) or {}
    user_id = request.headers.get("X-User-Id") or req_json.get("user_id") or "system"
    chat_id = (
        request.headers.get("X-Session-Id")
        or request.headers.get("X-Terminal-Context-Id")
        or req_json.get("chat_id")
        or ""
    )
    mode = str(req_json.get("mode") or "local").strip().lower()
    if mode != "local":
        return jsonify({
            "status": "error",
            "error": "Le worker coding gère uniquement mode='local' ; utiliser echo-client pour mode='ssh'.",
        }), 400

    name = str(req_json.get("name") or "").strip()
    raw_locked = req_json.get("agent_locked")
    agent_locked = bool(raw_locked) if raw_locked is not None else None

    try:
        session = TERMINAL_MANAGER.create_session(
            user_id=user_id,
            chat_id=chat_id,
            mode="local",
            name=name,
            agent_locked=agent_locked,
        )
    except TerminalQuotaExceededError as qe:
        return jsonify({
            "status": "error",
            "error_code": "terminal_quota_exceeded",
            "error": str(qe),
        }), 429
    except ValueError as ve:
        return jsonify({"status": "error", "error": str(ve)}), 400
    except Exception as e:
        return jsonify({"status": "error", "error": f"Erreur création session terminal : {str(e)}"}), 500

    return jsonify(session.to_dict())


@app.route('/api/terminals/<session_id>', methods=['GET'])
def get_terminal(session_id):
    """Vérifie l'existence et l'état d'une session terminal."""
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        return jsonify({"error": "Terminal session not found"}), 404
    return jsonify(session.to_dict())


@app.route('/api/terminals/<session_id>/buffer', methods=['GET'])
def get_terminal_buffer(session_id):
    """Lit la sortie nettoyée (sans séquences ANSI) d'une session terminale."""
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        return jsonify({"error": "Terminal session not found"}), 404
    try:
        tail_lines = int(request.args.get("tail_lines", TERMINAL_DEFAULT_READ_LINES))
    except (TypeError, ValueError):
        tail_lines = TERMINAL_DEFAULT_READ_LINES
    tail_lines = max(1, min(tail_lines, TERMINAL_MAX_READ_LINES))
    try:
        since_cursor = max(0, int(request.args.get("since_cursor", 0)))
    except (TypeError, ValueError):
        since_cursor = 0

    buf_data = session.read_clean_text(tail_lines=tail_lines, since_cursor=since_cursor)
    return jsonify({"session": session.to_dict(), **buf_data})


@app.route('/api/terminals/<session_id>/input', methods=['POST'])
def post_terminal_input(session_id):
    """Envoie une entrée ou un signal sur une session terminale (avec verrou agent)."""
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        return jsonify({"error": "Terminal session not found"}), 404

    req_json = request.get_json(silent=True) or {}
    actor = str(req_json.get("actor") or "agent").strip().lower()
    if not session.is_alive():
        return jsonify({
            "status": "error",
            "error_code": "terminal_closed",
            "session_id": session.id,
            "error": "Session terminale terminée.",
        }), 409

    if actor != "user" and session.agent_locked:
        return _build_terminal_locked_response(session, "Session terminale verrouillée en lecture seule.")

    sig_name = req_json.get("signal")
    raw_input = req_json.get("input")
    append_newline = bool(req_json.get("append_newline", True))
    try:
        wait_ms = max(0, min(int(req_json.get("wait_ms", TERMINAL_DEFAULT_WAIT_MS)), TERMINAL_MAX_WAIT_MS))
    except (TypeError, ValueError):
        wait_ms = TERMINAL_DEFAULT_WAIT_MS

    if sig_name is not None:
        sig_key = str(sig_name).strip().lower()
        if sig_key not in _TERMINAL_SIGNAL_MAP:
            return jsonify({"status": "error", "error": f"Signal terminal invalide : {sig_key}"}), 400
        try:
            repeat = max(1, min(int(req_json.get("signal_repeat", 1) or 1), 100))
        except (TypeError, ValueError):
            repeat = 1
        payload_str = (str(raw_input) if raw_input is not None else "") + _TERMINAL_SIGNAL_MAP[sig_key] * repeat
    elif raw_input is not None:
        text_input = str(raw_input)
        if append_newline and not text_input.endswith(("\n", "\r")):
            text_input += "\n"
        payload_str = text_input
    else:
        return jsonify({"status": "error", "error": "Paramètre 'input' ou 'signal' requis."}), 400

    with session.lock:
        prev_cursor = session.cursor

    session.write_input(payload_str)
    if wait_ms > 0:
        time.sleep(wait_ms / 1000.0)

    buf_data = session.read_clean_text(tail_lines=TERMINAL_DEFAULT_READ_LINES, since_cursor=prev_cursor)
    return jsonify({
        "status": "success",
        "session": session.to_dict(),
        **buf_data,
    })


@app.route('/api/terminals/<session_id>/lock', methods=['PATCH'])
def patch_terminal_lock(session_id):
    """Bascule le verrouillage agent (agent_locked) d'une session terminale."""
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        return jsonify({"error": "Terminal session not found"}), 404
    req_json = request.get_json(silent=True) or {}
    if "agent_locked" not in req_json:
        return jsonify({"status": "error", "error": "Champ 'agent_locked' requis."}), 400
    session.set_agent_locked(bool(req_json.get("agent_locked")))
    return jsonify(session.to_dict())


@app.route('/api/terminals/<session_id>', methods=['DELETE'])
def delete_terminal(session_id):
    """Termine une session terminal (refus 423 si actor=agent sur session verrouillée)."""
    session = TERMINAL_MANAGER.get_session(session_id)
    if session:
        actor = str(request.args.get("actor") or "").strip().lower()
        if actor == "agent" and session.agent_locked:
            return _build_terminal_locked_response(
                session,
                "Session terminale verrouillée : fermeture interdite à l'agent.",
            )
    TERMINAL_MANAGER.terminate_session(session_id)
    return jsonify({"status": "terminated", "id": session_id})


# ================================================================================
# ENDPOINT WEBSOCKET ASGI & WRAPPER STARLETTE
# ================================================================================

async def ws_terminal_endpoint(websocket: WebSocket):
    """Endpoint WebSocket bidirectionnel pour le streaming PTY XTerminal."""
    await websocket.accept()
    session_id = websocket.path_params.get("session_id", "")
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        await websocket.close(code=4004)
        return

    init_data = {}
    try:
        init_raw = await websocket.receive_text()
        parsed_init = json.loads(init_raw)
        if isinstance(parsed_init, dict):
            init_data = parsed_init
            if not session.chat_id and init_data.get("chat_id"):
                session.chat_id = init_data["chat_id"]
    except Exception:
        pass

    # Confirmer la liaison au chat
    await websocket.send_text(json.dumps({"type": "chat", "chat_id": session.chat_id}))

    # Envoyer le buffer accumulé si présent et initialiser le curseur propre à cette connexion WS
    with session.lock:
        buffered = bytes(session.buffer)
        curr_cursor = session.cursor
        is_trunc = session.truncated
    sent_cursor = curr_cursor

    try:
        client_cursor = int(init_data.get("cursor") or 0) if init_data.get("resume") else 0
    except (TypeError, ValueError):
        client_cursor = 0

    if client_cursor > 0 and curr_cursor >= client_cursor:
        delta = curr_cursor - client_cursor
        truncated_for_client = delta > len(buffered)
        to_send = buffered[-delta:] if delta > 0 else b""
    else:
        truncated_for_client = is_trunc
        to_send = buffered

    if to_send:
        await websocket.send_text(
            json.dumps({"type": "output", "end": curr_cursor, "truncated": truncated_for_client})
        )
        await websocket.send_bytes(to_send)

    if not session.is_alive():
        await websocket.close(code=1000)
        return

    stop_event = asyncio.Event()

    async def _reader():
        nonlocal sent_cursor
        loop = asyncio.get_running_loop()

        def read_next_chunk(cur: int):
            with session.cond:
                while session.cursor <= cur and session.alive and not stop_event.is_set():
                    if not session.cond.wait(timeout=0.25):
                        break
                curr_cur = session.cursor
                is_alive_now = session.is_alive()
                if curr_cur > cur:
                    delta = curr_cur - cur
                    buf_len = len(session.buffer)
                    trunc = delta > buf_len
                    chunk_bytes = bytes(session.buffer[-delta:])
                    return chunk_bytes, curr_cur, trunc, is_alive_now
                return b"", curr_cur, False, is_alive_now

        while not stop_event.is_set():
            chunk_bytes, curr_cur, trunc, is_alive_now = await loop.run_in_executor(
                None, read_next_chunk, sent_cursor
            )
            if chunk_bytes and not stop_event.is_set():
                try:
                    sent_cursor = curr_cur
                    await websocket.send_text(
                        json.dumps({"type": "output", "end": curr_cur, "truncated": trunc})
                    )
                    await websocket.send_bytes(chunk_bytes)
                except Exception:
                    break
            if not is_alive_now and curr_cur <= sent_cursor:
                break

    async def _writer():
        try:
            while not stop_event.is_set():
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if "bytes" in msg and msg["bytes"]:
                    session.write_input(msg["bytes"])
                elif "text" in msg and msg["text"]:
                    try:
                        payload = json.loads(msg["text"])
                        p_type = payload.get("type")
                        if p_type == "resize":
                            session.resize(int(payload.get("cols", 80)), int(payload.get("rows", 24)))
                            session.last_activity_at = time.time()
                        elif p_type == "ping":
                            await websocket.send_text(json.dumps({"type": "pong"}))
                        elif p_type == "chat":
                            c_id = payload.get("chat_id")
                            if not session.chat_id and c_id:
                                session.chat_id = c_id
                            await websocket.send_text(json.dumps({"type": "chat", "chat_id": session.chat_id}))
                        elif p_type == "activity":
                            session.last_activity_at = time.time()
                        elif p_type in ("ack", "auth"):
                            pass
                    except Exception as e:
                        logger.debug(f"Terminal WS JSON error: {e}")
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)
        finally:
            stop_event.set()
            with session.cond:
                session.cond.notify_all()

    tasks = [asyncio.create_task(_reader()), asyncio.create_task(_writer())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (asyncio.CancelledError, WebSocketDisconnect):
        pass
    finally:
        stop_event.set()
        with session.cond:
            session.cond.notify_all()
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        if not session.is_alive():
            try:
                await websocket.close(code=1000)
            except Exception:
                pass


def _list_listening_inodes_for_port(port: int) -> set[str]:
    inodes: set[str] = set()
    for proc_net in ("/proc/net/tcp", "/proc/net/tcp6"):
        if not os.path.exists(proc_net):
            continue
        try:
            with open(proc_net, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()[1:]
            for line in lines:
                parts = line.split()
                if len(parts) < 10:
                    continue
                local_addr = parts[1]
                state = parts[3].upper()
                inode = parts[9]
                if state != "0A" or inode == "0" or ":" not in local_addr:
                    continue
                try:
                    l_port = int(local_addr.rsplit(":", 1)[1], 16)
                except ValueError:
                    continue
                if l_port == port:
                    inodes.add(inode)
        except OSError:
            continue
    return inodes


def _verify_job_owns_tcp_port(hub, port: int) -> bool:
    if not isinstance(port, int) or port < 1024 or port > 65535 or port == 5000:
        return False
    if os.path.exists("/proc/net/tcp"):
        listening_inodes = _list_listening_inodes_for_port(port)
        if not listening_inodes:
            return False
        with hub.lock:
            for inode in listening_inodes:
                if (port, inode) in hub._verified_tcp_inodes:
                    return True
        target_pgid = getattr(hub, "job_pgid", None)
        if target_pgid is None:
            return False
        expected_targets = {f"socket:[{inode}]" for inode in listening_inodes}
        try:
            proc_entries = os.listdir("/proc")
        except OSError:
            return False
        for pid_str in proc_entries:
            if not pid_str.isdigit():
                continue
            pid = int(pid_str)
            try:
                if os.getpgid(pid) != target_pgid:
                    continue
                fd_dir = f"/proc/{pid}/fd"
                for fd_name in os.listdir(fd_dir):
                    try:
                        link_target = os.readlink(os.path.join(fd_dir, fd_name))
                    except OSError:
                        continue
                    if link_target in expected_targets:
                        inode = link_target[8:-1]
                        with hub.lock:
                            hub._verified_tcp_inodes.add((port, inode))
                        return True
            except (OSError, ValueError, ProcessLookupError):
                continue
        return False
    return hub.allocated_port is not None and port == hub.allocated_port


def _find_job_for_proxy(run_id: str, user_id: str | None = None, chat_id: str | None = None):
    safe_rid = _sanitize_id(run_id, default="")
    safe_uid = _sanitize_id(user_id) if user_id else ""
    safe_cid = _sanitize_id(chat_id, default="") if chat_id else ""
    if not safe_rid:
        return None
    return _lookup_job(safe_uid, safe_cid, safe_rid)


def _resolve_hub_app_target(hub, window_id: str | None):
    with hub.lock:
        if window_id:
            target = hub.app_targets.get(window_id)
        elif "default" in hub.app_targets:
            target = hub.app_targets["default"]
        elif hub.app_targets:
            target = next(iter(hub.app_targets.values()))
        else:
            target = None
    if target is None:
        return None, ("App target not registered", 404)
    kind, val = target
    if kind == "tcp" and not _verify_job_owns_tcp_port(hub, val):
        return None, ("Forbidden TCP port", 403)
    return target, None


async def app_http_proxy_endpoint(request):
    """Proxifie en streaming les requêtes HTTP vers le serveur applicatif UDS/TCP du sandbox."""
    run_id = request.path_params.get("run_id", "")
    wid = request.query_params.get("__echo_wid")
    job = _find_job_for_proxy(
        run_id,
        request.query_params.get("user_id"),
        request.query_params.get("chat_id"),
    )
    if job is None or job.get("canvas_hub") is None:
        return Response("Sandbox run not found", status_code=404)

    hub = job["canvas_hub"]
    target, err = _resolve_hub_app_target(hub, wid)
    if err is not None:
        return Response(err[0], status_code=err[1])

    with job["lock"]:
        job["last_activity_at"] = time.time()

    kind, val = target
    rel_path = (request.path_params.get("path") or "").lstrip("/")
    query_items = [(k, v) for k, v in request.query_params.multi_items() if k != "__echo_wid"]
    query_str = urlencode(query_items)
    base_url = "http://localhost" if kind == "uds" else f"http://127.0.0.1:{val}"
    target_url = f"{base_url}/{rel_path}" + (f"?{query_str}" if query_str else "")

    req_hop_by_hop = {
        "host", "connection", "keep-alive", "transfer-encoding",
        "te", "trailers", "upgrade", "proxy-authenticate",
        "proxy-authorization", "proxy-connection", "content-length",
    }
    fwd_headers = [(k, v) for k, v in request.headers.items() if k.lower() not in req_hop_by_hop]
    body = await request.body()

    accept_hdr = (request.headers.get("accept") or "").lower()
    wants_sse = "text/event-stream" in accept_hdr
    proxy_timeout = httpx.Timeout(connect=10.0, write=30.0, read=None if wants_sse else 300.0, pool=10.0)
    transport = httpx.AsyncHTTPTransport(uds=val) if kind == "uds" else None
    client = httpx.AsyncClient(transport=transport, follow_redirects=False, timeout=proxy_timeout)
    try:
        upstream_req = client.build_request(
            method=request.method,
            url=target_url,
            headers=fwd_headers,
            content=body if body else None,
        )
        upstream_resp = await client.send(upstream_req, stream=True)
    except Exception as exc:
        await client.aclose()
        return Response(f"Upstream app error: {exc}", status_code=502)

    resp_hop_by_hop = {
        "transfer-encoding", "connection", "keep-alive",
        "proxy-authenticate", "proxy-authorization", "te", "trailers", "upgrade",
    }
    resp_headers = [
        (k, v) for k, v in upstream_resp.headers.multi_items()
        if k.lower() not in resp_hop_by_hop
    ]
    upstream_ct = (upstream_resp.headers.get("content-type") or "").lower()
    is_sse = wants_sse or ("text/event-stream" in upstream_ct)

    async def _stream_body():
        try:
            async for chunk in upstream_resp.aiter_raw():
                if chunk:
                    with job["lock"]:
                        job["last_activity_at"] = time.time()
                    yield chunk
        finally:
            await upstream_resp.aclose()
            await client.aclose()

    resp = StreamingResponse(_stream_body(), status_code=upstream_resp.status_code)
    for k, v in resp_headers:
        resp.headers.append(k, v)
    if is_sse and not any(k.lower() == "x-accel-buffering" for k, _ in resp_headers):
        resp.headers["X-Accel-Buffering"] = "no"
    return resp


async def _relay_via_websockets(websocket: WebSocket, job: dict, kind: str, val, rel_path: str, query_str: str):
    suffix = f"/{rel_path}" if rel_path else "/"
    qs = f"?{query_str}" if query_str else ""
    if kind == "uds":
        unix_conn = getattr(websockets, "unix_connect", None)
        if unix_conn is None:
            ws_asyncio = getattr(websockets, "asyncio", None)
            ws_client = getattr(ws_asyncio, "client", None) if ws_asyncio else None
            unix_conn = getattr(ws_client, "unix_connect", None) if ws_client else None
        if unix_conn is None:
            raise RuntimeError("websockets.unix_connect unavailable")
        conn_ctx = unix_conn(val, f"ws://localhost{suffix}{qs}")
    else:
        conn_ctx = websockets.connect(f"ws://127.0.0.1:{val}{suffix}{qs}")

    async with conn_ctx as upstream:
        stop_event = asyncio.Event()

        async def _c2u():
            try:
                while not stop_event.is_set():
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    with job["lock"]:
                        job["last_activity_at"] = time.time()
                    if "text" in msg and msg["text"] is not None:
                        await upstream.send(msg["text"])
                    elif "bytes" in msg and msg["bytes"] is not None:
                        await upstream.send(msg["bytes"])
            except (WebSocketDisconnect, _WsConnectionClosed, asyncio.CancelledError):
                pass
            finally:
                stop_event.set()

        async def _u2c():
            try:
                while not stop_event.is_set():
                    data = await upstream.recv()
                    with job["lock"]:
                        job["last_activity_at"] = time.time()
                    if isinstance(data, bytes):
                        await websocket.send_bytes(data)
                    else:
                        await websocket.send_text(str(data))
            except (WebSocketDisconnect, _WsConnectionClosed, asyncio.CancelledError):
                pass
            finally:
                stop_event.set()

        async def _touch_loop():
            try:
                while not stop_event.is_set():
                    await asyncio.sleep(60.0)
                    if stop_event.is_set():
                        break
                    with job["lock"]:
                        job["last_activity_at"] = time.time()
            except asyncio.CancelledError:
                pass

        tasks = [
            asyncio.create_task(_c2u()),
            asyncio.create_task(_u2c()),
            asyncio.create_task(_touch_loop()),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop_event.set()
            for t in tasks:
                t.cancel()
            for t in tasks:
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass


async def ws_app_proxy_endpoint(websocket: WebSocket):
    """Proxifie en full-duplex (TEXT/BINARY) les WebSockets vers le serveur applicatif sandbox."""
    run_id = websocket.path_params.get("run_id", "")
    wid = websocket.query_params.get("__echo_wid")
    job = _find_job_for_proxy(
        run_id,
        websocket.query_params.get("user_id"),
        websocket.query_params.get("chat_id"),
    )
    await websocket.accept()
    if job is None or job.get("canvas_hub") is None:
        try:
            await websocket.close(code=4404)
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)
        return

    hub = job["canvas_hub"]
    target, err = _resolve_hub_app_target(hub, wid)
    if err is not None:
        try:
            await websocket.close(code=4403 if err[1] == 403 else 4404)
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)
        return

    kind, val = target
    rel_path = (websocket.path_params.get("path") or "").lstrip("/")
    query_items = [(k, v) for k, v in websocket.query_params.multi_items() if k != "__echo_wid"]
    query_str = urlencode(query_items)

    try:
        if websockets is not None:
            await _relay_via_websockets(websocket, job, kind, val, rel_path, query_str)
        else:
            await websocket.close(code=1011)
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)
    finally:
        try:
            await websocket.close(code=1000)
        except Exception as exc:
            logger.warning("sandbox_event callback failed (%s): %s", type(exc).__name__, exc)


def _clean_terminal_exec_output(raw_slice_text: str, marker_start: int, clean_cmd: str, token: str) -> str:
    """Nettoie la sortie capturée avant le marqueur de fin (retire ANSI/CR et échos techniques)."""
    raw_before = raw_slice_text[:marker_start]
    cleaned = _strip_ansi_and_cr(raw_before)
    if not cleaned:
        return ""
    lines = cleaned.splitlines()

    osc_needle = f"echo_done;{token};"
    win_needle = f"__ECHO_DONE_{token}_"
    cmd_lines = [ln.strip() for ln in clean_cmd.splitlines() if ln.strip()]

    idx = 0
    if idx < len(lines):
        first_stripped = lines[idx].strip()
        if first_stripped == "{" or re.match(r"^.*(?:\$|#|>) \{\s*$", lines[idx]):
            idx += 1

    cmd_idx = 0
    while idx < len(lines) and cmd_idx < len(cmd_lines):
        cur_ln = lines[idx].strip()
        cur_no_ps2 = cur_ln[2:].strip() if cur_ln.startswith("> ") else cur_ln
        cur_after_gt = cur_ln.split(">", 1)[-1].strip() if ">" in cur_ln else cur_ln
        target_cmd = cmd_lines[cmd_idx]
        if cur_ln == target_cmd or cur_no_ps2 == target_cmd or cur_after_gt == target_cmd:
            idx += 1
            cmd_idx += 1
        else:
            break

    filtered: list[str] = []
    for ln in lines[idx:]:
        if osc_needle in ln or win_needle in ln:
            continue
        stripped_ln = ln.strip()
        if stripped_ln.startswith("}; __echo_rc=$?;") or stripped_ln.startswith("> }; __echo_rc=$?;"):
            continue
        filtered.append(ln)

    while filtered and filtered[0] == "":
        filtered.pop(0)
    while filtered and filtered[-1] == "":
        filtered.pop()
    return "\n".join(filtered)


async def api_exec_terminal_endpoint(request):
    """Exécute une commande bornée avec marqueur de fin dans une session terminale active (non-bloquant)."""
    session_id = request.path_params.get("session_id", "")
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        return JSONResponse(
            {"status": "error", "error_code": "not_found", "error": "Terminal session not found"},
            status_code=404,
        )

    try:
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}

    actor = str(body.get("actor") or "agent").strip().lower()
    clean_cmd = str(body.get("command") or "").strip()
    try:
        raw_timeout = body.get("timeout", TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC)
        timeout_sec = max(
            1,
            min(
                int(raw_timeout if raw_timeout is not None else TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC),
                TERMINAL_MAX_EXEC_TIMEOUT_SEC,
            ),
        )
    except (TypeError, ValueError):
        timeout_sec = TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC

    if not clean_cmd:
        return JSONResponse(
            {"status": "error", "error_code": "invalid_arguments", "error": "Paramètre 'command' requis."},
            status_code=400,
        )

    if not session.is_alive():
        return JSONResponse(
            {
                "status": "error",
                "error_code": "terminal_closed",
                "session_id": session.id,
                "error": "Session terminale terminée.",
            },
            status_code=409,
        )

    if actor != "user" and session.agent_locked:
        return JSONResponse(
            {
                "status": "error",
                "error_code": "terminal_locked",
                "session_id": session.id,
                "name": session.name,
                "agent_locked": True,
                "error": "Session terminale verrouillée en lecture seule.",
            },
            status_code=423,
        )

    with session.lock:
        if session.exec_in_progress:
            return JSONResponse(
                {
                    "status": "error",
                    "error_code": "terminal_busy",
                    "session_id": session.id,
                    "error": "Une commande est déjà en cours d'exécution dans ce terminal.",
                },
                status_code=409,
            )
        session.exec_in_progress = True
        prev_cursor = session.cursor

    try:
        token = uuid.uuid4().hex[:8]
        if os.name == "nt" and not session.is_pty:
            wrapped_input = f"{clean_cmd}\r\ncall echo __ECHO_DONE_{token}_%ERRORLEVEL%__\r\n"
        else:
            wrapped_input = (
                f"{{\n{clean_cmd}\n}}; __echo_rc=$?; "
                f"printf '\\033]777;echo_done;{token};%d\\007' $__echo_rc\n"
            )

        marker_re = re.compile(rf"(?:\x1b\]777;echo_done;{token};(-?\d+)\x07|__ECHO_DONE_{token}_(-?\d+)__)")
        session.write_input(wrapped_input)
        deadline = time.monotonic() + float(timeout_sec)

        while True:
            with session.lock:
                buffered = bytes(session.buffer)
                curr_cursor = session.cursor
                session.last_activity_at = time.time()

            delta = curr_cursor - prev_cursor
            truncated_slice = delta > len(buffered)
            raw_bytes = buffered[-delta:] if delta > 0 else b""
            raw_text = raw_bytes.decode("utf-8", errors="replace")

            m = marker_re.search(raw_text)
            if m is not None:
                rc_str = m.group(1) if m.group(1) is not None else m.group(2)
                exit_code = int(rc_str)
                cleaned_out = _clean_terminal_exec_output(raw_text, m.start(), clean_cmd, token)
                if len(cleaned_out) > TERMINAL_MAX_BUFFER_BYTES:
                    cleaned_out = cleaned_out[-TERMINAL_MAX_BUFFER_BYTES:]
                    truncated_slice = True
                resp_payload = {
                    "status": "success" if exit_code == 0 else "error",
                    "exit_code": exit_code,
                    "output": cleaned_out,
                    "session": session.to_dict(),
                    "cursor": curr_cursor,
                    "truncated": truncated_slice,
                }
                if exit_code != 0:
                    resp_payload["error_code"] = "execution_failed"
                    resp_payload["error"] = f"Commande terminée avec le code {exit_code}."
                return JSONResponse(resp_payload, status_code=200)

            if not session.is_alive():
                await asyncio.sleep(0.05)
                with session.lock:
                    buffered = bytes(session.buffer)
                    curr_cursor = session.cursor
                delta = curr_cursor - prev_cursor
                truncated_slice = delta > len(buffered)
                raw_bytes = buffered[-delta:] if delta > 0 else b""
                raw_text = raw_bytes.decode("utf-8", errors="replace")
                m = marker_re.search(raw_text)
                if m is not None:
                    rc_str = m.group(1) if m.group(1) is not None else m.group(2)
                    exit_code = int(rc_str)
                    cleaned_out = _clean_terminal_exec_output(raw_text, m.start(), clean_cmd, token)
                else:
                    exit_code = session.proc.poll() if session.proc and session.proc.poll() is not None else 0
                    cleaned_out = _clean_terminal_exec_output(raw_text, len(raw_text), clean_cmd, token)
                if len(cleaned_out) > TERMINAL_MAX_BUFFER_BYTES:
                    cleaned_out = cleaned_out[-TERMINAL_MAX_BUFFER_BYTES:]
                    truncated_slice = True
                resp_payload = {
                    "status": "success" if exit_code == 0 else "error",
                    "exit_code": exit_code,
                    "output": cleaned_out,
                    "session": session.to_dict(),
                    "cursor": curr_cursor,
                    "truncated": truncated_slice,
                }
                if exit_code != 0:
                    resp_payload["error_code"] = "execution_failed"
                    resp_payload["error"] = f"Commande terminée avec le code {exit_code}."
                return JSONResponse(resp_payload, status_code=200)

            if time.monotonic() >= deadline:
                if session.is_alive():
                    session.write_input("\x03")
                    await asyncio.sleep(0.15)
                with session.lock:
                    buffered = bytes(session.buffer)
                    curr_cursor = session.cursor
                delta = curr_cursor - prev_cursor
                truncated_slice = delta > len(buffered)
                raw_bytes = buffered[-delta:] if delta > 0 else b""
                raw_text = raw_bytes.decode("utf-8", errors="replace")
                partial_out = _clean_terminal_exec_output(raw_text, len(raw_text), clean_cmd, token)
                if len(partial_out) > TERMINAL_MAX_BUFFER_BYTES:
                    partial_out = partial_out[-TERMINAL_MAX_BUFFER_BYTES:]
                    truncated_slice = True
                return JSONResponse(
                    {
                        "status": "error",
                        "error_code": "execution_timeout",
                        "exit_code": -1,
                        "error": f"Délai d'exécution dépassé ({timeout_sec}s). Signal SIGINT (Ctrl+C) envoyé au terminal.",
                        "output": partial_out,
                        "session": session.to_dict(),
                        "cursor": curr_cursor,
                        "truncated": truncated_slice,
                    },
                    status_code=200,
                )

            await asyncio.sleep(0.03)
    finally:
        with session.lock:
            session.exec_in_progress = False
            session.last_activity_at = time.time()


asgi_app = Starlette(
    routes=[
        WebSocketRoute("/api/terminals/{session_id}", ws_terminal_endpoint),
        Route("/api/terminals/{session_id}/exec", api_exec_terminal_endpoint, methods=["POST"]),
        WebSocketRoute("/ws/app/{run_id}", ws_app_proxy_endpoint),
        WebSocketRoute("/ws/app/{run_id}/{path:path}", ws_app_proxy_endpoint),
        Route(
            "/app_proxy/{run_id}",
            app_http_proxy_endpoint,
            methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
        ),
        Route(
            "/app_proxy/{run_id}/{path:path}",
            app_http_proxy_endpoint,
            methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
        ),
        Mount("/", app=WSGIMiddleware(app)),
    ]
)
if EchoTraceASGIMiddleware is not None:
    asgi_app.add_middleware(EchoTraceASGIMiddleware)


if __name__ == '__main__':
    uvicorn.run(asgi_app, host='0.0.0.0', port=5000)
