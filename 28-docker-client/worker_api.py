# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO CLIENT WORKER API
VERSION : 6.69.0.1
AUTEUR : Wilfried BARNAVON
DATE MAJ : 2026-12-27

================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.0.1: Rebuffering du flux PUT /api/sftp/{sftp_sid}/upload par blocs de SFTP_CHUNK_BYTES (256 Kio).
# 6.68.28.1: Purge des sentinelles exec internes via echo_terminal_codec.strip_exec_sentinels() dans TerminalSession.read_clean_text.
# 6.68.14.1: Verrouillage session.chat_id sur handshake et messages WS type="chat" (garde not session.chat_id).
# 6.44.1.1: Intégration du codec SSOT echo_terminal_codec (profils auto/posix/cmd/powershell/raw, détection prompt, normalisation PTY \r, /api/ssh/probe shell).
# 6.44.0.1: Factorisation _build_asyncssh_connect_kwargs et ajout de la route ASGI POST /api/ssh/probe (SFTP + shell PTY).

import asyncio
import errno
import inspect
import json
import logging
import logging.config
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
from pathlib import Path
from typing import Any

try:
    import asyncssh  # type: ignore[import-not-found]
except ImportError:
    asyncssh = None

for _echo_libs_candidate in ("/app/echo_libs", str(Path(__file__).resolve().parent.parent / "14-owui-libs")):
    if os.path.isdir(_echo_libs_candidate) and _echo_libs_candidate not in sys.path:
        sys.path.insert(0, _echo_libs_candidate)

import echo_constants as _echo_constants  # noqa: E402
from echo_constants import (  # noqa: E402
    TERMINAL_DEAD_RETENTION_SEC,
    TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
    TERMINAL_DEFAULT_READ_LINES,
    TERMINAL_DEFAULT_WAIT_MS,
    TERMINAL_MAX_BUFFER_BYTES,
    TERMINAL_MAX_EXEC_TIMEOUT_SEC,
    TERMINAL_MAX_GLOBAL as _SSOT_TERMINAL_MAX_GLOBAL,
    TERMINAL_MAX_READ_LINES as _SSOT_TERMINAL_MAX_READ_LINES,
    TERMINAL_MAX_SSH_PER_CHAT as _SSOT_TERMINAL_MAX_SSH_PER_CHAT,
    TERMINAL_MAX_WAIT_MS,
    TERMINAL_SSH_IDLE_TTL_SEC as _SSOT_TERMINAL_SSH_IDLE_TTL_SEC,
)
from echo_terminal_codec import (  # noqa: E402
    SSH_SHELL_DEFAULT,
    TERMINAL_SIGNAL_MAP,
    build_exec_payload,
    clean_exec_output,
    detect_shell_profile,
    looks_like_prompt_tail,
    normalize_pty_input,
    normalize_shell_profile,
    strip_ansi_and_cr,
    strip_exec_sentinels,
)

TERMINAL_SESSION_PREFIX_SSH = getattr(_echo_constants, "TERMINAL_SESSION_PREFIX_SSH", "ssht_")

from flask import Flask, jsonify, request  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.middleware.wsgi import WSGIMiddleware  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import (  # noqa: E402
    JSONResponse,
    StreamingResponse,
)
from starlette.routing import Mount, Route, WebSocketRoute  # noqa: E402
from starlette.websockets import WebSocket, WebSocketDisconnect  # noqa: E402
import uvicorn  # noqa: E402

if os.path.exists('/app/logging.json'):
    with open('/app/logging.json', 'rb') as f:
        logging.config.dictConfig(json.loads(f.read().decode("utf-8")))
else:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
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
        except Exception:
            pass
        return True


logging.getLogger("werkzeug").addFilter(RateLimitHealthCheckFilter())

app = Flask(__name__)

TERMINAL_SSH_IDLE_TTL_SEC = _SSOT_TERMINAL_SSH_IDLE_TTL_SEC
TERMINAL_MAX_READ_LINES = _SSOT_TERMINAL_MAX_READ_LINES
TERMINAL_MAX_SSH_PER_CHAT = int(os.environ.get("TERMINAL_MAX_SSH_PER_CHAT", _SSOT_TERMINAL_MAX_SSH_PER_CHAT))
TERMINAL_MAX_GLOBAL = int(os.environ.get("TERMINAL_MAX_GLOBAL", _SSOT_TERMINAL_MAX_GLOBAL))

SFTP_SESSION_PREFIX = getattr(
    _echo_constants, "SFTP_SESSION_PREFIX", "sftp_"
)
SFTP_IDLE_TTL_SEC = float(
    getattr(_echo_constants, "SFTP_IDLE_TTL_SEC", 1800.0)
)
SFTP_MAX_PER_CHAT = int(
    os.environ.get(
        "SFTP_MAX_PER_CHAT",
        getattr(_echo_constants, "SFTP_MAX_PER_CHAT", 8),
    )
)
SFTP_MAX_GLOBAL = int(
    os.environ.get(
        "SFTP_MAX_GLOBAL",
        getattr(_echo_constants, "SFTP_MAX_GLOBAL", 64),
    )
)
SFTP_CHUNK_BYTES = int(getattr(_echo_constants, "SFTP_CHUNK_BYTES", 262144))
SFTP_OP_TIMEOUT_SEC = float(
    getattr(_echo_constants, "SFTP_OP_TIMEOUT_SEC", 30.0)
)
SFTP_LIST_MAX_ENTRIES = int(
    getattr(_echo_constants, "SFTP_LIST_MAX_ENTRIES", 500)
)
SSH_PROBE_TIMEOUT_SEC = float(
    getattr(_echo_constants, "SSH_PROBE_TIMEOUT_SEC", 15.0)
)

_SSH_IDENT_RE = re.compile(r"^[A-Za-z0-9._:@-]+$")
_strip_ansi_and_cr = strip_ansi_and_cr


def _sanitize_id(val, default="system"):
    if not val:
        return default
    cleaned = "".join(x for x in str(val) if x.isalnum() or x in "-_")
    return cleaned or default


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


def _normalize_ssh_private_key(raw_key: str) -> str:
    """Normalise une clé privée PEM/OpenSSH (CRLF, \\n littéraux et découpage 64 car./ligne)."""
    cleaned = raw_key.replace("\\n", "\n").replace("\r\n", "\n").replace("\r", "\n").strip()
    match = re.match(
        r"^(-----BEGIN [A-Z0-9 ]+-----)\s*(.*?)\s*(-----END [A-Z0-9 ]+-----)$",
        cleaned,
        re.DOTALL,
    )
    if not match:
        return cleaned + "\n"
    header, body, footer = match.groups()
    body_compact = re.sub(r"\s+", "", body)
    wrapped = "\n".join(body_compact[i:i + 64] for i in range(0, len(body_compact), 64))
    return f"{header}\n{wrapped}\n{footer}\n"


def _validate_ssh_config(
    host: Any,
    port: Any,
    user: Any,
    password: str = "",
    private_key: str = "",
    certificate: str = "",
) -> dict[str, Any]:
    """Valide et normalise les paramètres d'authentification SSH/SFTP."""
    host_str = str(host or "").strip()
    user_str = str(user or "").strip()

    if not host_str or not user_str:
        raise ValueError("Champs SSH requis : host et user.")

    if (
        host_str.startswith("-")
        or user_str.startswith("-")
        or not _SSH_IDENT_RE.match(host_str)
        or not _SSH_IDENT_RE.match(user_str)
    ):
        raise ValueError("Paramètre host ou user invalide.")

    try:
        port_int = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Port SSH invalide.") from exc
    if not (1 <= port_int <= 65535):
        raise ValueError("Port SSH hors plage (1-65535).")

    key_str = str(private_key or "")
    pass_str = str(password or "")
    cert_clean = (
        str(certificate or "")
        .replace("\\n", "\n")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .strip()
    )
    has_key = bool(key_str.strip())
    has_password = bool(pass_str)

    if cert_clean and not has_key:
        raise ValueError(
            "Un certificat SSH nécessite une clé privée associée (private_key)."
        )
    if not has_key and not has_password:
        raise ValueError(
            "Authentification SSH requise : private_key ou password manquant."
        )

    return {
        "host": host_str,
        "port": port_int,
        "user": user_str,
        "password": pass_str,
        "private_key": key_str,
        "certificate": cert_clean,
        "has_key": has_key,
        "has_password": has_password,
    }


def _prepare_ssh_auth(
    ssh_tmp_dir: str,
    host: str,
    port: int,
    user: str,
    password: str = "",
    private_key: str = "",
    certificate: str = "",
) -> tuple[list[str], dict[str, str]]:
    """Prépare fichiers temporaires (0600), known_hosts, env et commande ssh."""
    cfg = _validate_ssh_config(
        host=host,
        port=port,
        user=user,
        password=password,
        private_key=private_key,
        certificate=certificate,
    )
    host_str = cfg["host"]
    port_int = cfg["port"]
    user_str = cfg["user"]
    pass_str = cfg["password"]
    key_str = cfg["private_key"]
    cert_clean = cfg["certificate"]
    has_key = cfg["has_key"]
    has_password = cfg["has_password"]

    os.makedirs(ssh_tmp_dir, exist_ok=True)
    try:
        os.chmod(ssh_tmp_dir, 0o700)
    except Exception:
        pass

    known_hosts_path = os.path.join(ssh_tmp_dir, "known_hosts")
    env_overrides: dict[str, str] = {
        "HOME": ssh_tmp_dir,
        "TERM": "xterm-256color",
    }

    ssh_args: list[str] = [
        "ssh",
        "-tt",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={known_hosts_path}",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
        "-p", str(port_int),
    ]

    if has_key:
        key_file = os.path.join(ssh_tmp_dir, "id_key")
        with open(key_file, "w", encoding="utf-8") as kf:
            kf.write(_normalize_ssh_private_key(key_str))
        os.chmod(key_file, 0o600)

        if cert_clean:
            cert_file = os.path.join(ssh_tmp_dir, "id_key-cert.pub")
            with open(cert_file, "w", encoding="utf-8") as cf:
                cf.write(cert_clean + "\n")
            os.chmod(cert_file, 0o600)

        ssh_args.extend(["-i", key_file, "-o", "IdentitiesOnly=yes"])
        if cert_clean:
            ssh_args.extend(["-o", f"CertificateFile={cert_file}"])

        if has_password:
            env_overrides["SSHPASS"] = pass_str
            ssh_args = ["sshpass", "-e", "-P", "assphrase"] + ssh_args
        else:
            ssh_args.extend(["-o", "BatchMode=yes"])
    else:
        env_overrides["SSHPASS"] = pass_str
        ssh_args.extend([
            "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "PubkeyAuthentication=no",
        ])
        ssh_args = ["sshpass", "-e"] + ssh_args

    ssh_args.append(f"{user_str}@{host_str}")
    return ssh_args, env_overrides


class TerminalSession:
    def __init__(
        self,
        session_id: str,
        user_id: str,
        chat_id: str,
        mode: str = "ssh",
        name: str = "SSH",
        account_id: str = "",
        agent_locked: bool | None = None,
        ssh_config: dict | None = None,
    ):
        norm_mode = str(mode or "ssh").strip().lower()
        if norm_mode != "ssh":
            raise ValueError("Le worker client gère uniquement mode='ssh'.")

        self.id = session_id
        self.user_id = user_id
        self.chat_id = chat_id
        self.mode = "ssh"
        self.account_id = str(account_id or "").strip()
        self.name = str(name or "").strip() or self.account_id or "SSH"
        self.ssh_config = dict(ssh_config or {})
        self.configured_shell = normalize_shell_profile(
            self.ssh_config.get("shell"), allow_auto=True, default=SSH_SHELL_DEFAULT
        )
        self.shell_profile: str | None = (
            None if self.configured_shell == "auto" else self.configured_shell
        )

        ssh_host = str(self.ssh_config.get("host") or "").strip()
        ssh_user = str(self.ssh_config.get("user") or "").strip()
        try:
            ssh_port = int(self.ssh_config.get("port") or 22)
        except (TypeError, ValueError):
            ssh_port = 22
        self.target = f"{ssh_user}@{ssh_host}:{ssh_port}"

        self.created_at = time.time()
        self.last_activity_at = self.created_at
        self._ssh_tmp_dir: str | None = None
        self.cursor = 0
        self.max_buffer = TERMINAL_MAX_BUFFER_BYTES
        self.buffer = bytearray()
        self.truncated = False
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.exec_in_progress = False
        self.alive = True
        self.is_pty = False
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
    ):
        """Lance le sous-processus PTY ou pipe (point d'extension testable)."""
        if use_pty and slave_fd is not None:
            import fcntl
            import termios

            def _attach_ctty():
                os.setsid()
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            return subprocess.Popen(
                cmd,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                preexec_fn=_attach_ctty,
                close_fds=True,
                env=env,
            )

        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            bufsize=0,
        )

    def _start(self):
        self._ssh_tmp_dir = tempfile.mkdtemp(prefix="echo_ssh_term_")
        try:
            os.chmod(self._ssh_tmp_dir, 0o700)
        except Exception:
            pass
        try:
            ssh_port = int(self.ssh_config.get("port") or 22)
        except (TypeError, ValueError) as exc:
            raise ValueError("Port SSH invalide.") from exc

        ssh_cmd_args, env_overrides = _prepare_ssh_auth(
            ssh_tmp_dir=self._ssh_tmp_dir,
            host=str(self.ssh_config.get("host") or ""),
            port=ssh_port,
            user=str(self.ssh_config.get("user") or ""),
            password=str(self.ssh_config.get("password") or ""),
            private_key=str(self.ssh_config.get("private_key") or ""),
            certificate=str(self.ssh_config.get("certificate") or ""),
        )
        spawn_env = os.environ.copy()
        spawn_env.update(env_overrides)
        spawn_env["HOME"] = self._ssh_tmp_dir

        has_pty = False
        try:
            import pty
            has_pty = hasattr(pty, "openpty") and hasattr(os, "fork")
        except ImportError:
            has_pty = False

        if has_pty:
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

            try:
                self.proc = self._spawn_session_process(
                    ssh_cmd_args,
                    use_pty=True,
                    slave_fd=slave_fd,
                    env=spawn_env,
                )
            finally:
                os.close(slave_fd)
        else:
            # Fallback portable multi-plateforme (tests locaux .venv Windows sans PTY)
            if shutil.which("ssh"):
                host_ssh_args = list(ssh_cmd_args)
                if host_ssh_args and host_ssh_args[0] == "sshpass" and not shutil.which("sshpass"):
                    if len(host_ssh_args) >= 4 and host_ssh_args[1] == "-e" and host_ssh_args[2] == "-P":
                        host_ssh_args = host_ssh_args[4:]
                    elif len(host_ssh_args) >= 2 and host_ssh_args[1] == "-e":
                        host_ssh_args = host_ssh_args[2:]
                cmd = host_ssh_args
            elif os.name == "nt":
                cmd = ["cmd.exe", "/q"]
            else:
                shell_bin = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
                cmd = [shell_bin, "-i"]

            self.proc = self._spawn_session_process(cmd, use_pty=False, env=spawn_env)

        self.reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self.reader_thread.start()
        if has_pty and self.proc is not None:
            for _ in range(5):
                rc = self.proc.poll()
                if rc is not None:
                    break
                time.sleep(0.01)
            rc = self.proc.poll()
            if rc is not None:
                self.reader_thread.join(timeout=0.2)
                err_detail = self.read_clean_text(tail_lines=20).get("text", "").strip()
                raise RuntimeError(f"Échec immédiat au démarrage du terminal SSH : {err_detail or f'code {rc}'}")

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

    def resolve_shell_profile(self, *, fallback: str = "posix") -> str:
        """Résout et mémorise le profil shell concret de la session."""
        if self.shell_profile:
            return self.shell_profile
        with self.lock:
            buf_text = bytes(self.buffer).decode("utf-8", errors="replace")
        if buf_text.strip():
            detected = detect_shell_profile(buf_text)
            self.shell_profile = detected
            return detected
        return fallback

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
            "shell_profile": self.shell_profile or self.configured_shell,
            "alive": self.is_alive(),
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
        if self._ssh_tmp_dir:
            shutil.rmtree(self._ssh_tmp_dir, ignore_errors=True)
            self._ssh_tmp_dir = None


class TerminalQuotaExceededError(Exception):
    """Levée lorsque le quota maximal de sessions terminales SSH actives est atteint."""


class TerminalSessionManager:
    def __init__(self):
        self._sessions: dict[str, TerminalSession] = {}
        self._lock = threading.Lock()

    def _allocate_session_name(
        self,
        safe_uid: str,
        safe_cid: str,
        raw_name: str,
        account_id: str,
        ssh_config: dict | None,
    ) -> str:
        explicit = str(raw_name or "").strip()
        if explicit:
            return explicit
        base_name = str(account_id or "").strip() or str((ssh_config or {}).get("host") or "").strip() or "SSH"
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
        mode: str = "ssh",
        name: str = "",
        account_id: str = "",
        agent_locked: bool | None = None,
        ssh_config: dict | None = None,
    ) -> TerminalSession:
        norm_mode = str(mode or "ssh").strip().lower()
        if norm_mode != "ssh":
            raise ValueError("Le worker client gère uniquement mode='ssh'.")

        safe_uid = _sanitize_id(user_id)
        safe_cid = _sanitize_id(chat_id, default="")
        norm_account = str(account_id or "").strip()

        quota_err_msg = None
        with self._lock:
            to_terminate = self._prune_sessions()
            alive_global = sum(1 for s in self._sessions.values() if s.is_alive())
            if alive_global >= TERMINAL_MAX_GLOBAL:
                quota_err_msg = f"Quota global atteint ({TERMINAL_MAX_GLOBAL} sessions terminales actives simultanées)."
            else:
                active_ssh_count = sum(
                    1
                    for s in self._sessions.values()
                    if s.is_alive() and s.user_id == safe_uid and s.chat_id == safe_cid and s.mode == "ssh"
                )
                if active_ssh_count >= TERMINAL_MAX_SSH_PER_CHAT:
                    quota_err_msg = (
                        f"Quota atteint : maximum {TERMINAL_MAX_SSH_PER_CHAT} terminaux SSH distants simultanés "
                        "par conversation. Réutiliser un terminal actif ou en fermer un."
                    )
            if quota_err_msg is None:
                resolved_name = self._allocate_session_name(
                    safe_uid=safe_uid,
                    safe_cid=safe_cid,
                    raw_name=name,
                    account_id=norm_account,
                    ssh_config=ssh_config,
                )
        for dead_sess in to_terminate:
            dead_sess.terminate()
        if quota_err_msg is not None:
            raise TerminalQuotaExceededError(quota_err_msg)

        session_id = f"{TERMINAL_SESSION_PREFIX_SSH}{uuid.uuid4().hex[:12]}"
        session = TerminalSession(
            session_id=session_id,
            user_id=safe_uid,
            chat_id=safe_cid,
            mode="ssh",
            name=resolved_name,
            account_id=norm_account,
            agent_locked=agent_locked,
            ssh_config=ssh_config,
        )
        with self._lock:
            self._sessions[session_id] = session
        logger.info(
            f"🖥️ Terminal SSH session CREATED | ID: {session_id} | "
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
            logger.info(f"🛑 Terminal SSH session TERMINATED | ID: {session_id}")

    def _prune_sessions(self) -> list[TerminalSession]:
        """Élagage des sessions mortes ou inactives au-delà du TTL SSH (appelé sous lock)."""
        now = time.time()
        to_del: list[str] = []
        for sid, s in self._sessions.items():
            if s.exec_in_progress:
                continue
            if not s.is_alive() and (now - s.created_at > TERMINAL_DEAD_RETENTION_SEC):
                to_del.append(sid)
            elif (now - s.last_activity_at) > TERMINAL_SSH_IDLE_TTL_SEC:
                to_del.append(sid)
        removed: list[TerminalSession] = []
        for sid in to_del:
            sess = self._sessions.pop(sid, None)
            if sess is not None:
                removed.append(sess)
        return removed


TERMINAL_MANAGER = TerminalSessionManager()


class SftpQuotaExceededError(Exception):
    """Levée lorsque le quota maximal de sessions SFTP actives est atteint."""


def _validate_remote_path(
    raw_path: Any,
    *,
    allow_empty_default: str = "",
) -> str:
    """Valide un chemin distant POSIX pour les opérations SFTP."""
    if raw_path is None:
        cleaned = ""
    elif isinstance(raw_path, str):
        cleaned = raw_path.strip()
    else:
        cleaned = str(raw_path).strip()
    if "\x00" in cleaned:
        raise ValueError("Chemin distant invalide (octet nul interdit).")
    if not cleaned:
        if allow_empty_default:
            return allow_empty_default
        raise ValueError("Chemin distant SFTP requis.")
    return cleaned


def _serialize_sftp_attrs(
    name: str,
    full_path: str,
    attrs: Any,
) -> dict[str, Any]:
    """Sérialise les attributs SFTP (asyncssh ou mock) en dict JSON."""
    perms = getattr(attrs, "permissions", None) if attrs is not None else None
    ftype = getattr(attrs, "type", None) if attrs is not None else None
    is_dir = False
    is_link = False

    if isinstance(perms, int):
        is_dir = stat.S_ISDIR(perms)
        is_link = stat.S_ISLNK(perms)

    dir_type = (
        getattr(asyncssh, "FILEXFER_TYPE_DIRECTORY", 2)
        if asyncssh is not None
        else 2
    )
    lnk_type = (
        getattr(asyncssh, "FILEXFER_TYPE_SYMLINK", 3)
        if asyncssh is not None
        else 3
    )
    if not is_dir and ftype == dir_type:
        is_dir = True
    if not is_link and ftype == lnk_type:
        is_link = True

    if perms is None and ftype is None and attrs is not None:
        raw_is_dir = getattr(attrs, "is_dir", None)
        raw_is_link = getattr(attrs, "is_link", None)
        if isinstance(raw_is_dir, bool):
            is_dir = raw_is_dir
        if isinstance(raw_is_link, bool):
            is_link = raw_is_link

    raw_size = getattr(attrs, "size", None) if attrs is not None else None
    size = int(raw_size) if isinstance(raw_size, (int, float)) else None
    raw_mtime = getattr(attrs, "mtime", None) if attrs is not None else None
    mtime = float(raw_mtime) if isinstance(raw_mtime, (int, float)) else None
    return {
        "name": name,
        "path": full_path,
        "is_dir": is_dir,
        "is_link": is_link,
        "size": size,
        "mtime": mtime,
        "permissions": perms if isinstance(perms, int) else None,
    }


def _map_sftp_exception(exc: Exception) -> tuple[int, str, str]:
    """Traduit une exception asyncssh ou stdlib en (status, code, message)."""
    if asyncssh is not None:
        no_such = getattr(asyncssh, "SFTPNoSuchFile", None)
        perm_sftp = getattr(asyncssh, "SFTPPermissionDenied", None)
        perm_ssh = getattr(asyncssh, "PermissionDenied", None)
        exists_sftp = getattr(asyncssh, "SFTPFileAlreadyExists", None)
        fail_sftp = getattr(asyncssh, "SFTPFailure", None)
        base_ssh = getattr(asyncssh, "Error", None)

        if no_such and isinstance(exc, no_such):
            return 404, "sftp_not_found", str(exc) or "Ressource introuvable."
        perm_types = tuple(t for t in (perm_sftp, perm_ssh) if t is not None)
        if perm_types and isinstance(exc, perm_types):
            return (
                403,
                "sftp_permission_denied",
                str(exc) or "Permission SFTP refusée.",
            )
        if exists_sftp and isinstance(exc, exists_sftp):
            return (
                409,
                "sftp_already_exists",
                str(exc) or "La ressource distante existe déjà.",
            )
        if fail_sftp and isinstance(exc, fail_sftp):
            return 409, "sftp_failure", str(exc) or "Opération SFTP impossible."
        if base_ssh and isinstance(exc, base_ssh):
            return (
                502,
                "sftp_connection_error",
                str(exc) or "Erreur de protocole SSH/SFTP.",
            )

    if isinstance(exc, FileNotFoundError):
        return 404, "sftp_not_found", str(exc) or "Ressource introuvable."
    if isinstance(exc, PermissionError):
        return (
            403,
            "sftp_permission_denied",
            str(exc) or "Permission SFTP refusée.",
        )
    if isinstance(exc, FileExistsError):
        return (
            409,
            "sftp_already_exists",
            str(exc) or "La ressource distante existe déjà.",
        )
    if isinstance(exc, IsADirectoryError):
        return (
            409,
            "sftp_is_directory",
            str(exc) or "La cible distante est un répertoire.",
        )
    if isinstance(exc, asyncio.TimeoutError):
        return 502, "sftp_timeout", str(exc) or "Délai SFTP dépassé."
    if isinstance(exc, OSError):
        return 502, "sftp_io_error", str(exc) or "Erreur d'entrée/sortie SFTP."
    if isinstance(exc, ValueError):
        return 400, "invalid_arguments", str(exc)
    return 500, "sftp_internal_error", str(exc) or "Erreur SFTP interne."


def _build_asyncssh_connect_kwargs(
    cfg: dict[str, Any],
    known_hosts_path: str | None,
) -> dict[str, Any]:
    """Construit les arguments asyncssh.connect depuis une config SSH validée."""
    has_kh = bool(known_hosts_path and os.path.exists(known_hosts_path))
    connect_kwargs: dict[str, Any] = {
        "host": cfg["host"],
        "port": cfg["port"],
        "username": cfg["user"],
        "known_hosts": known_hosts_path if has_kh else None,
        "connect_timeout": 10,
        "keepalive_interval": 15,
        "keepalive_count_max": 3,
    }

    if cfg["has_key"]:
        norm_key = _normalize_ssh_private_key(cfg["private_key"])
        passphrase = cfg["password"] if cfg["has_password"] else None
        pkey = asyncssh.import_private_key(norm_key, passphrase=passphrase)
        if cfg["certificate"]:
            cert = asyncssh.import_certificate(cfg["certificate"])
            connect_kwargs["client_keys"] = [(pkey, cert)]
        else:
            connect_kwargs["client_keys"] = [pkey]
        connect_kwargs["preferred_auth"] = ["publickey"]
    else:
        connect_kwargs["password"] = cfg["password"]
        connect_kwargs["preferred_auth"] = [
            "password",
            "keyboard-interactive",
        ]
    return connect_kwargs


class SftpSession:
    """Session SFTP asynchrone persistante sur connexion SSH asyncssh."""

    def __init__(
        self,
        user_id: str,
        chat_id: str,
        account_id: str = "",
        ssh_config: dict | None = None,
    ):
        cfg = dict(ssh_config or {})
        raw_port = cfg.get("port")
        port_val = 22 if raw_port is None or raw_port == "" else raw_port
        self.ssh_config = _validate_ssh_config(
            host=cfg.get("host"),
            port=port_val,
            user=cfg.get("user"),
            password=cfg.get("password", ""),
            private_key=cfg.get("private_key", ""),
            certificate=cfg.get("certificate", ""),
        )
        self.id = f"{SFTP_SESSION_PREFIX}{uuid.uuid4().hex[:12]}"
        self.user_id = user_id
        self.chat_id = chat_id
        self.account_id = str(account_id or "").strip()
        host = self.ssh_config["host"]
        port = self.ssh_config["port"]
        user = self.ssh_config["user"]
        self.target = f"{user}@{host}:{port}"
        self.created_at = time.time()
        self.last_activity_at = self.created_at
        self._ssh_tmp_dir: str | None = None
        self._conn: Any = None
        self._sftp: Any = None
        self._active_ops: int = 0
        self.alive: bool = False

    async def connect(self) -> None:
        if asyncssh is None:
            raise RuntimeError("Le module asyncssh est requis pour SFTP.")

        self._ssh_tmp_dir = tempfile.mkdtemp(prefix="echo_sftp_")
        try:
            os.chmod(self._ssh_tmp_dir, 0o700)
        except Exception:
            pass

        known_hosts_path = os.path.join(self._ssh_tmp_dir, "known_hosts")
        has_kh = os.path.exists(known_hosts_path)
        connect_kwargs = _build_asyncssh_connect_kwargs(
            self.ssh_config, known_hosts_path
        )

        try:
            self._conn = await asyncssh.connect(**connect_kwargs)
            if not has_kh:
                try:
                    host_key = self._conn.get_server_host_key()
                    if host_key is not None:
                        pub = host_key.export_public_key()
                        if isinstance(pub, bytes):
                            pub = pub.decode("utf-8", errors="replace")
                        pub_str = str(pub or "").strip()
                        if pub_str:
                            h = self.ssh_config["host"]
                            p = self.ssh_config["port"]
                            entry = f"[{h}]:{p}" if p != 22 else h
                            with open(
                                known_hosts_path, "w", encoding="utf-8"
                            ) as kh:
                                kh.write(f"{entry} {pub_str}\n")
                            os.chmod(known_hosts_path, 0o600)
                except Exception:
                    pass
            self._sftp = await self._conn.start_sftp_client()
            self.alive = True
            self.last_activity_at = time.time()
        except Exception:
            await self.close()
            raise

    def is_alive(self) -> bool:
        if not self.alive or self._conn is None or self._sftp is None:
            return False
        is_closed_fn = getattr(self._conn, "is_closed", None)
        if callable(is_closed_fn):
            try:
                closed_val = is_closed_fn()
                if isinstance(closed_val, bool) and closed_val:
                    return False
            except Exception:
                return False
        return True

    def begin_op(self) -> None:
        self._active_ops += 1
        self.last_activity_at = time.time()

    def end_op(self) -> None:
        self._active_ops = max(0, self._active_ops - 1)
        self.last_activity_at = time.time()

    async def close(self) -> None:
        self.alive = False
        sftp = self._sftp
        conn = self._conn
        self._sftp = None
        self._conn = None

        if sftp is not None:
            for attr in ("exit", "close"):
                fn = getattr(sftp, attr, None)
                if callable(fn):
                    try:
                        res = fn()
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:
                        pass
                    break

        if conn is not None:
            try:
                close_fn = getattr(conn, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res
            except Exception:
                pass
            try:
                wait_fn = getattr(conn, "wait_closed", None)
                if callable(wait_fn):
                    res = wait_fn()
                    if asyncio.iscoroutine(res):
                        await asyncio.wait_for(res, timeout=2.0)
            except Exception:
                pass

        if self._ssh_tmp_dir:
            shutil.rmtree(self._ssh_tmp_dir, ignore_errors=True)
            self._ssh_tmp_dir = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "chat_id": self.chat_id,
            "account_id": self.account_id,
            "target": self.target,
            "host": self.ssh_config["host"],
            "port": self.ssh_config["port"],
            "user": self.ssh_config["user"],
            "alive": self.is_alive(),
            "created_at": self.created_at,
            "last_activity_at": self.last_activity_at,
        }


class SftpSessionManager:
    """Gestionnaire asynchrone de sessions SFTP avec isolation par boucle."""

    def __init__(self):
        self._sessions: dict[str, SftpSession] = {}
        self._loop_locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Lock
        ] = weakref.WeakKeyDictionary()

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._loop_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._loop_locks[loop] = lock
        return lock

    def _prune_expired_locked(self) -> list[SftpSession]:
        now = time.time()
        to_del: list[str] = []
        for sid, sess in self._sessions.items():
            if sess._active_ops > 0:
                continue
            idle = now - sess.last_activity_at
            if not sess.is_alive() or idle > SFTP_IDLE_TTL_SEC:
                to_del.append(sid)
        removed: list[SftpSession] = []
        for sid in to_del:
            sess = self._sessions.pop(sid, None)
            if sess is not None:
                removed.append(sess)
        return removed

    async def get_or_connect(
        self,
        user_id: str,
        chat_id: str,
        account_id: str,
        ssh_config: dict | None,
    ) -> SftpSession:
        safe_uid = _sanitize_id(user_id)
        safe_cid = _sanitize_id(chat_id, default="")
        norm_acc = str(account_id or "").strip()

        cfg = dict(ssh_config or {})
        raw_port = cfg.get("port")
        port_val = 22 if raw_port is None or raw_port == "" else raw_port
        validated_cfg = _validate_ssh_config(
            host=cfg.get("host"),
            port=port_val,
            user=cfg.get("user"),
            password=cfg.get("password", ""),
            private_key=cfg.get("private_key", ""),
            certificate=cfg.get("certificate", ""),
        )
        wanted_endpoint = (
            validated_cfg["host"],
            validated_cfg["port"],
            validated_cfg["user"],
        )

        to_close: list[SftpSession] = []
        reused_session: SftpSession | None = None
        quota_err_msg: str | None = None

        async with self._get_lock():
            to_close.extend(self._prune_expired_locked())

            matching_ids = [
                sid
                for sid, s in self._sessions.items()
                if (
                    s.user_id == safe_uid
                    and s.chat_id == safe_cid
                    and s.account_id == norm_acc
                )
            ]
            for sid in matching_ids:
                existing = self._sessions.get(sid)
                if existing is None:
                    continue
                cur_endpoint = (
                    existing.ssh_config["host"],
                    existing.ssh_config["port"],
                    existing.ssh_config["user"],
                )
                if (
                    reused_session is None
                    and existing.is_alive()
                    and cur_endpoint == wanted_endpoint
                ):
                    existing.last_activity_at = time.time()
                    reused_session = existing
                else:
                    popped = self._sessions.pop(sid, None)
                    if popped is not None:
                        to_close.append(popped)

            if reused_session is None:
                alive_global = sum(
                    1 for s in self._sessions.values() if s.is_alive()
                )
                if alive_global >= SFTP_MAX_GLOBAL:
                    quota_err_msg = (
                        f"Quota global SFTP atteint ({SFTP_MAX_GLOBAL} "
                        "sessions actives simultanées)."
                    )
                else:
                    chat_count = sum(
                        1
                        for s in self._sessions.values()
                        if (
                            s.is_alive()
                            and s.user_id == safe_uid
                            and s.chat_id == safe_cid
                        )
                    )
                    if chat_count >= SFTP_MAX_PER_CHAT:
                        quota_err_msg = (
                            f"Quota SFTP atteint : max {SFTP_MAX_PER_CHAT} "
                            "sessions par conversation."
                        )

        for dead in to_close:
            await dead.close()

        if reused_session is not None:
            return reused_session
        if quota_err_msg is not None:
            raise SftpQuotaExceededError(quota_err_msg)

        session = SftpSession(
            user_id=safe_uid,
            chat_id=safe_cid,
            account_id=norm_acc,
            ssh_config=validated_cfg,
        )
        await session.connect()
        async with self._get_lock():
            self._sessions[session.id] = session
        logger.info(
            f"📁 SFTP session CONNECTED | ID: {session.id} | "
            f"Target: {session.target} | User: {safe_uid} | Chat: {safe_cid}"
        )
        return session

    def get_owned_session(
        self,
        sftp_sid: str,
        user_id: str,
        chat_id: str,
    ) -> tuple[SftpSession | None, int, str]:
        session = self._sessions.get(sftp_sid)
        if session is None:
            return None, 404, "not_found"
        safe_uid = _sanitize_id(user_id)
        safe_cid = _sanitize_id(chat_id, default="")
        if session.user_id != safe_uid or session.chat_id != safe_cid:
            return None, 403, "forbidden"
        return session, 200, ""

    async def close_session(
        self,
        sftp_sid: str,
        user_id: str = "",
        chat_id: str = "",
    ) -> tuple[bool, int, str]:
        async with self._get_lock():
            session = self._sessions.get(sftp_sid)
            if session is None:
                return False, 404, "not_found"
            if user_id or chat_id:
                safe_uid = _sanitize_id(user_id)
                safe_cid = _sanitize_id(chat_id, default="")
                if session.user_id != safe_uid or session.chat_id != safe_cid:
                    return False, 403, "forbidden"
            self._sessions.pop(sftp_sid, None)
        await session.close()
        logger.info(f"🛑 SFTP session CLOSED | ID: {sftp_sid}")
        return True, 200, ""


SFTP_MANAGER = SftpSessionManager()


# ================================================================================
# ROUTES FLASK REST & TERMINAL SSH
# ================================================================================

@app.route('/health', methods=['GET'])
def health():
    """Healthcheck pour Docker Compose."""
    return jsonify({"status": "ok"})


@app.route('/api/config', methods=['GET'])
def terminal_config():
    """Configuration déclarative des fonctionnalités requise par Open WebUI."""
    return jsonify({
        "features": {
            "terminal": True,
            "sftp": True,
            "desktop": False,
        }
    })


@app.route('/openapi.json', methods=['GET'])
def openapi_spec():
    """Spécification OpenAPI minimale pour découverte et connexion Open WebUI."""
    return jsonify({
        "openapi": "3.1.0",
        "info": {
            "title": "ECHO Client Worker",
            "version": "6.43.14.1",
        },
        "paths": {},
    })


_TERMINAL_SIGNAL_MAP = TERMINAL_SIGNAL_MAP


@app.route('/api/terminals', methods=['GET'])
def list_terminals():
    """Liste les sessions terminales SSH actives filtrées par user_id/chat_id."""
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
    """Crée une session terminal interactive PTY SSH."""
    req_json = request.get_json(silent=True) or {}
    user_id = request.headers.get("X-User-Id") or req_json.get("user_id") or "system"
    chat_id = (
        request.headers.get("X-Session-Id")
        or request.headers.get("X-Terminal-Context-Id")
        or req_json.get("chat_id")
        or ""
    )
    mode = str(req_json.get("mode") or "ssh").strip().lower()
    if mode != "ssh":
        return jsonify({
            "status": "error",
            "error": f"Le worker client gère uniquement mode='ssh' (reçu : {mode}).",
        }), 400

    name = str(req_json.get("name") or "").strip()
    account_id = str(req_json.get("account_id") or "").strip()
    ssh_config = req_json.get("ssh_config") if isinstance(req_json.get("ssh_config"), dict) else None
    if not ssh_config:
        return jsonify({"status": "error", "error": "Configuration ssh_config requise pour mode='ssh'."}), 400

    try:
        session = TERMINAL_MANAGER.create_session(
            user_id=user_id,
            chat_id=chat_id,
            mode="ssh",
            name=name,
            account_id=account_id,
            ssh_config=ssh_config,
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
    """Envoie une entrée ou un signal sur une session terminale SSH."""
    session = TERMINAL_MANAGER.get_session(session_id)
    if not session:
        return jsonify({"error": "Terminal session not found"}), 404

    req_json = request.get_json(silent=True) or {}
    if not session.is_alive():
        return jsonify({
            "status": "error",
            "error_code": "terminal_closed",
            "session_id": session.id,
            "error": "Session terminale terminée.",
        }), 409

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
        eol = "\r" if session.is_pty else ("\r\n" if os.name == "nt" else "\n")
        payload_str = normalize_pty_input(
            str(raw_input), append_newline=append_newline, eol=eol
        )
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


@app.route('/api/terminals/<session_id>', methods=['DELETE'])
def delete_terminal(session_id):
    """Termine une session terminal SSH."""
    TERMINAL_MANAGER.terminate_session(session_id)
    return jsonify({"status": "terminated", "id": session_id})


# ================================================================================
# ENDPOINTS WEBSOCKET & EXEC ASGI STARLETTE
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

    await websocket.send_text(json.dumps({"type": "chat", "chat_id": session.chat_id}))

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
        except Exception:
            pass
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


def _clean_terminal_exec_output(
    raw_slice_text: str,
    marker_start: int | None,
    clean_cmd: str,
    token: str,
    shell_profile: str = "posix",
) -> str:
    """Nettoie la sortie capturée avant le marqueur de fin selon le profil shell."""
    return clean_exec_output(
        raw_slice_text, marker_start, clean_cmd, token, shell_profile=shell_profile
    )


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
        if session.shell_profile is None:
            wait_limit = min(0.30, max(0.0, 1.0 - (time.time() - session.created_at)))
            wait_end = time.monotonic() + wait_limit
            while time.monotonic() < wait_end:
                with session.lock:
                    if len(session.buffer) > 0:
                        break
                if not session.is_alive():
                    break
                await asyncio.sleep(0.05)

        active_shell = session.resolve_shell_profile(fallback="posix")
        eol = "\r" if session.is_pty else ("\r\n" if os.name == "nt" else "\n")
        token = uuid.uuid4().hex[:8]
        wrapped_input, marker_re = build_exec_payload(
            clean_cmd, token, active_shell, eol=eol
        )
        session.write_input(wrapped_input)
        deadline = time.monotonic() + float(timeout_sec)

        if marker_re is not None:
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
                    rc_str = next((g for g in m.groups() if g is not None), "0")
                    exit_code = int(rc_str)
                    cleaned_out = _clean_terminal_exec_output(
                        raw_text, m.start(), clean_cmd, token, shell_profile=active_shell
                    )
                    if len(cleaned_out) > TERMINAL_MAX_BUFFER_BYTES:
                        cleaned_out = cleaned_out[-TERMINAL_MAX_BUFFER_BYTES:]
                        truncated_slice = True
                    resp_payload = {
                        "status": "success" if exit_code == 0 else "error",
                        "exit_code": exit_code,
                        "shell_profile": active_shell,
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
                        rc_str = next((g for g in m.groups() if g is not None), "0")
                        exit_code = int(rc_str)
                        cleaned_out = _clean_terminal_exec_output(
                            raw_text, m.start(), clean_cmd, token, shell_profile=active_shell
                        )
                    else:
                        exit_code = session.proc.poll() if session.proc and session.proc.poll() is not None else 0
                        cleaned_out = _clean_terminal_exec_output(
                            raw_text, len(raw_text), clean_cmd, token, shell_profile=active_shell
                        )
                    if len(cleaned_out) > TERMINAL_MAX_BUFFER_BYTES:
                        cleaned_out = cleaned_out[-TERMINAL_MAX_BUFFER_BYTES:]
                        truncated_slice = True
                    resp_payload = {
                        "status": "success" if exit_code == 0 else "error",
                        "exit_code": exit_code,
                        "shell_profile": active_shell,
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
                    partial_out = _clean_terminal_exec_output(
                        raw_text, len(raw_text), clean_cmd, token, shell_profile=active_shell
                    )
                    if len(partial_out) > TERMINAL_MAX_BUFFER_BYTES:
                        partial_out = partial_out[-TERMINAL_MAX_BUFFER_BYTES:]
                        truncated_slice = True
                    return JSONResponse(
                        {
                            "status": "error",
                            "error_code": "execution_timeout",
                            "exit_code": -1,
                            "shell_profile": active_shell,
                            "error": (
                                f"Délai d'exécution dépassé ({timeout_sec}s). "
                                "Signal SIGINT (Ctrl+C) envoyé au terminal."
                            ),
                            "output": partial_out,
                            "session": session.to_dict(),
                            "cursor": curr_cursor,
                            "truncated": truncated_slice,
                        },
                        status_code=200,
                    )

                await asyncio.sleep(0.03)
        else:
            start_mono = time.monotonic()
            last_change_mono = start_mono
            last_raw_len = 0
            prompt_seen = False

            while True:
                with session.lock:
                    buffered = bytes(session.buffer)
                    curr_cursor = session.cursor
                    session.last_activity_at = time.time()

                delta = curr_cursor - prev_cursor
                truncated_slice = delta > len(buffered)
                raw_bytes = buffered[-delta:] if delta > 0 else b""
                raw_text = raw_bytes.decode("utf-8", errors="replace")

                now_mono = time.monotonic()
                if len(raw_text) != last_raw_len:
                    last_raw_len = len(raw_text)
                    last_change_mono = now_mono

                cleaned_probe = strip_ansi_and_cr(raw_text)
                prompt_seen = looks_like_prompt_tail(cleaned_probe)
                alive_now = session.is_alive()
                quiet_elapsed = now_mono - last_change_mono
                since_start = now_mono - start_mono

                if (
                    not alive_now
                    or (prompt_seen and quiet_elapsed >= 0.35 and since_start >= 0.15)
                    or (quiet_elapsed >= 1.5 and since_start >= 0.30 and last_raw_len > 0)
                    or now_mono >= deadline
                ):
                    if not alive_now:
                        await asyncio.sleep(0.05)
                        with session.lock:
                            buffered = bytes(session.buffer)
                            curr_cursor = session.cursor
                        delta = curr_cursor - prev_cursor
                        truncated_slice = delta > len(buffered)
                        raw_bytes = buffered[-delta:] if delta > 0 else b""
                        raw_text = raw_bytes.decode("utf-8", errors="replace")
                        cleaned_probe = strip_ansi_and_cr(raw_text)
                        prompt_seen = looks_like_prompt_tail(cleaned_probe)

                    cleaned_out = _clean_terminal_exec_output(
                        raw_text, None, clean_cmd, token, shell_profile="raw"
                    )
                    if len(cleaned_out) > TERMINAL_MAX_BUFFER_BYTES:
                        cleaned_out = cleaned_out[-TERMINAL_MAX_BUFFER_BYTES:]
                        truncated_slice = True
                    return JSONResponse(
                        {
                            "status": "success",
                            "exit_code": None,
                            "still_running": bool(alive_now and not prompt_seen),
                            "shell_profile": "raw",
                            "output": cleaned_out,
                            "session": session.to_dict(),
                            "cursor": curr_cursor,
                            "truncated": truncated_slice,
                        },
                        status_code=200,
                    )

                await asyncio.sleep(0.05)
    finally:
        with session.lock:
            session.exec_in_progress = False
            session.last_activity_at = time.time()


# ================================================================================
# ENDPOINTS SFTP ASGI STARLETTE
# ================================================================================


def _extract_sftp_owner(
    request: Request,
    body: dict | None = None,
) -> tuple[str, str]:
    """Extrait (user_id, chat_id) depuis headers, query ou corps JSON."""
    payload = body or {}
    user_id = (
        request.headers.get("X-User-Id")
        or request.query_params.get("user_id")
        or payload.get("user_id")
        or "system"
    )
    chat_id = (
        request.headers.get("X-Session-Id")
        or request.headers.get("X-Terminal-Context-Id")
        or request.query_params.get("chat_id")
        or payload.get("chat_id")
        or ""
    )
    return str(user_id), str(chat_id)


def _sftp_error_response(
    status_code: int,
    error_code: str,
    message: str,
) -> JSONResponse:
    return JSONResponse(
        {
            "status": "error",
            "error_code": error_code,
            "error": message,
        },
        status_code=status_code,
    )


async def _read_json_body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _get_active_sftp_session(
    request: Request,
    body: dict | None = None,
) -> tuple[SftpSession | None, JSONResponse | None]:
    sftp_sid = request.path_params.get("sftp_sid", "")
    user_id, chat_id = _extract_sftp_owner(request, body)
    session, status, err_code = SFTP_MANAGER.get_owned_session(
        sftp_sid, user_id, chat_id
    )
    if session is None:
        msg = (
            "Session SFTP introuvable."
            if status == 404
            else "Accès à la session SFTP refusé."
        )
        return None, _sftp_error_response(status, err_code, msg)
    if not session.is_alive():
        return None, _sftp_error_response(
            409, "sftp_closed", "Session SFTP fermée."
        )
    return session, None


async def api_sftp_connect(request: Request) -> JSONResponse:
    """Ouvre ou réutilise une session SFTP persistante."""
    body = await _read_json_body(request)
    user_id, chat_id = _extract_sftp_owner(request, body)
    account_id = str(body.get("account_id") or "").strip()
    raw_cfg = body.get("ssh_config")
    ssh_config = raw_cfg if isinstance(raw_cfg, dict) else None
    if not ssh_config:
        return _sftp_error_response(
            400, "invalid_arguments", "Configuration ssh_config requise."
        )
    try:
        session = await asyncio.wait_for(
            SFTP_MANAGER.get_or_connect(
                user_id=user_id,
                chat_id=chat_id,
                account_id=account_id,
                ssh_config=ssh_config,
            ),
            timeout=SFTP_OP_TIMEOUT_SEC,
        )
    except SftpQuotaExceededError as qe:
        return _sftp_error_response(429, "sftp_quota_exceeded", str(qe))
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)

    return JSONResponse(session.to_dict(), status_code=200)


async def api_sftp_close(request: Request) -> JSONResponse:
    """Ferme explicitement une session SFTP."""
    sftp_sid = request.path_params.get("sftp_sid", "")
    user_id, chat_id = _extract_sftp_owner(request)
    closed, status, err_code = await SFTP_MANAGER.close_session(
        sftp_sid, user_id=user_id, chat_id=chat_id
    )
    if not closed:
        msg = (
            "Session SFTP introuvable."
            if status == 404
            else "Accès à la session SFTP refusé."
        )
        return _sftp_error_response(status, err_code, msg)
    return JSONResponse(
        {"status": "terminated", "id": sftp_sid}, status_code=200
    )


async def api_sftp_list(request: Request) -> JSONResponse:
    """Liste le contenu d'un répertoire distant SFTP."""
    body = await _read_json_body(request)
    session, err_resp = _get_active_sftp_session(request, body)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        target_path = _validate_remote_path(
            body.get("path", ""), allow_empty_default="."
        )
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    session.begin_op()
    try:
        resolved = await asyncio.wait_for(
            session._sftp.realpath(target_path), timeout=SFTP_OP_TIMEOUT_SEC
        )
        raw_items = await asyncio.wait_for(
            session._sftp.readdir(resolved), timeout=SFTP_OP_TIMEOUT_SEC
        )
        entries: list[dict[str, Any]] = []
        for item in raw_items:
            name = getattr(item, "filename", None) or str(item)
            if name in (".", ".."):
                continue
            attrs = getattr(item, "attrs", None)
            full_path = posixpath.join(resolved, name)
            entries.append(_serialize_sftp_attrs(name, full_path, attrs))
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        total = len(entries)
        truncated = total > SFTP_LIST_MAX_ENTRIES
        if truncated:
            entries = entries[:SFTP_LIST_MAX_ENTRIES]
        return JSONResponse(
            {
                "path": resolved,
                "entries": entries,
                "truncated": truncated,
                "total": total,
            },
            status_code=200,
        )
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)
    finally:
        session.end_op()


async def api_sftp_stat(request: Request) -> JSONResponse:
    """Retourne les métadonnées d'un chemin distant SFTP."""
    body = await _read_json_body(request)
    session, err_resp = _get_active_sftp_session(request, body)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        target_path = _validate_remote_path(body.get("path", ""))
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    follow = body.get("follow_symlinks", True) is not False
    session.begin_op()
    try:
        resolved = await asyncio.wait_for(
            session._sftp.realpath(target_path), timeout=SFTP_OP_TIMEOUT_SEC
        )
        stat_coro = (
            session._sftp.stat(resolved)
            if follow
            else session._sftp.lstat(resolved)
        )
        attrs = await asyncio.wait_for(stat_coro, timeout=SFTP_OP_TIMEOUT_SEC)
        name = posixpath.basename(resolved.rstrip("/")) or resolved
        return JSONResponse(
            _serialize_sftp_attrs(name, resolved, attrs), status_code=200
        )
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)
    finally:
        session.end_op()


async def api_sftp_mkdir(request: Request) -> JSONResponse:
    """Crée un répertoire distant SFTP."""
    body = await _read_json_body(request)
    session, err_resp = _get_active_sftp_session(request, body)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        target_path = _validate_remote_path(body.get("path", ""))
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    parents = bool(body.get("parents", False))
    session.begin_op()
    try:
        if parents:
            await asyncio.wait_for(
                session._sftp.makedirs(target_path, exist_ok=True),
                timeout=SFTP_OP_TIMEOUT_SEC,
            )
        else:
            await asyncio.wait_for(
                session._sftp.mkdir(target_path),
                timeout=SFTP_OP_TIMEOUT_SEC,
            )
        return JSONResponse(
            {"status": "success", "path": target_path}, status_code=200
        )
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)
    finally:
        session.end_op()


async def api_sftp_rename(request: Request) -> JSONResponse:
    """Renomme ou déplace un fichier ou répertoire distant SFTP."""
    body = await _read_json_body(request)
    session, err_resp = _get_active_sftp_session(request, body)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        old_path = _validate_remote_path(body.get("old_path", ""))
        new_path = _validate_remote_path(body.get("new_path", ""))
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    session.begin_op()
    try:
        await asyncio.wait_for(
            session._sftp.rename(old_path, new_path),
            timeout=SFTP_OP_TIMEOUT_SEC,
        )
        return JSONResponse(
            {
                "status": "success",
                "old_path": old_path,
                "new_path": new_path,
            },
            status_code=200,
        )
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)
    finally:
        session.end_op()


async def api_sftp_delete(request: Request) -> JSONResponse:
    """Supprime un fichier ou répertoire distant SFTP."""
    body = await _read_json_body(request)
    session, err_resp = _get_active_sftp_session(request, body)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        target_path = _validate_remote_path(body.get("path", ""))
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    recursive = bool(body.get("recursive", False))
    session.begin_op()
    try:
        attrs = await asyncio.wait_for(
            session._sftp.lstat(target_path), timeout=SFTP_OP_TIMEOUT_SEC
        )
        meta = _serialize_sftp_attrs("", target_path, attrs)
        if meta["is_dir"]:
            if recursive:
                await asyncio.wait_for(
                    session._sftp.rmtree(target_path),
                    timeout=SFTP_OP_TIMEOUT_SEC,
                )
            else:
                await asyncio.wait_for(
                    session._sftp.rmdir(target_path),
                    timeout=SFTP_OP_TIMEOUT_SEC,
                )
        else:
            await asyncio.wait_for(
                session._sftp.remove(target_path),
                timeout=SFTP_OP_TIMEOUT_SEC,
            )
        return JSONResponse(
            {"status": "success", "path": target_path}, status_code=200
        )
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)
    finally:
        session.end_op()


async def api_sftp_download(
    request: Request,
) -> StreamingResponse | JSONResponse:
    """Streame le téléchargement d'un fichier distant SFTP."""
    session, err_resp = _get_active_sftp_session(request)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        remote_path = _validate_remote_path(
            request.query_params.get("path", "")
        )
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    session.begin_op()
    rf: Any = None
    try:
        resolved = await asyncio.wait_for(
            session._sftp.realpath(remote_path), timeout=SFTP_OP_TIMEOUT_SEC
        )
        attrs = await asyncio.wait_for(
            session._sftp.stat(resolved), timeout=SFTP_OP_TIMEOUT_SEC
        )
        meta = _serialize_sftp_attrs(
            posixpath.basename(resolved), resolved, attrs
        )
        if meta["is_dir"]:
            session.end_op()
            return _sftp_error_response(
                409,
                "sftp_is_directory",
                "Impossible de télécharger un répertoire.",
            )
        rf = await asyncio.wait_for(
            session._sftp.open(resolved, "rb"), timeout=SFTP_OP_TIMEOUT_SEC
        )
    except Exception as exc:
        if rf is not None:
            try:
                close_res = rf.close()
                if asyncio.iscoroutine(close_res):
                    await close_res
            except Exception:
                pass
        session.end_op()
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)

    headers: dict[str, str] = {"X-Remote-Path": resolved}
    if meta["size"] is not None:
        headers["X-File-Size"] = str(meta["size"])
    if meta["mtime"] is not None:
        headers["X-Remote-Mtime"] = str(meta["mtime"])

    async def _stream_chunks():
        try:
            while True:
                chunk = await asyncio.wait_for(
                    rf.read(SFTP_CHUNK_BYTES),
                    timeout=SFTP_OP_TIMEOUT_SEC,
                )
                if not chunk:
                    break
                session.last_activity_at = time.time()
                yield chunk
        finally:
            try:
                close_res = rf.close()
                if asyncio.iscoroutine(close_res):
                    await close_res
            except Exception:
                pass
            session.end_op()

    return StreamingResponse(
        _stream_chunks(),
        media_type="application/octet-stream",
        headers=headers,
    )


async def api_sftp_upload(request: Request) -> JSONResponse:
    """Streame le téléversement d'un fichier vers la cible SFTP."""
    session, err_resp = _get_active_sftp_session(request)
    if err_resp is not None or session is None:
        return err_resp  # type: ignore[return-value]
    try:
        remote_path = _validate_remote_path(
            request.query_params.get("path", "")
        )
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    raw_ow = str(
        request.query_params.get("overwrite", "false")
    ).strip().lower()
    overwrite = raw_ow in ("1", "true", "yes", "on")

    session.begin_op()
    try:
        if not overwrite:
            exists = await asyncio.wait_for(
                session._sftp.exists(remote_path), timeout=SFTP_OP_TIMEOUT_SEC
            )
            if exists:
                return _sftp_error_response(
                    409,
                    "sftp_already_exists",
                    "Le fichier distant existe déjà.",
                )

        total_bytes = 0
        wf = await asyncio.wait_for(
            session._sftp.open(remote_path, "wb"), timeout=SFTP_OP_TIMEOUT_SEC
        )
        try:
            buf = bytearray()
            async for chunk in request.stream():
                if not chunk:
                    continue
                buf.extend(chunk)
                while len(buf) >= SFTP_CHUNK_BYTES:
                    block = bytes(buf[:SFTP_CHUNK_BYTES])
                    del buf[:SFTP_CHUNK_BYTES]
                    await asyncio.wait_for(
                        wf.write(block), timeout=SFTP_OP_TIMEOUT_SEC
                    )
                    total_bytes += len(block)
                    session.last_activity_at = time.time()
            if buf:
                block = bytes(buf)
                buf.clear()
                await asyncio.wait_for(
                    wf.write(block), timeout=SFTP_OP_TIMEOUT_SEC
                )
                total_bytes += len(block)
                session.last_activity_at = time.time()
        finally:
            close_res = wf.close()
            if asyncio.iscoroutine(close_res):
                await close_res

        return JSONResponse(
            {
                "status": "success",
                "path": remote_path,
                "size": total_bytes,
            },
            status_code=200,
        )
    except Exception as exc:
        status, err_code, msg = _map_sftp_exception(exc)
        return _sftp_error_response(status, err_code, msg)
    finally:
        session.end_op()


async def api_ssh_probe(request: Request) -> JSONResponse:
    """Teste les capacités réelles SSH (PTY) et SFTP sur une même connexion."""
    body = await _read_json_body(request)
    if "ssh_config" in body:
        raw_cfg = body.get("ssh_config")
        if not isinstance(raw_cfg, dict):
            return _sftp_error_response(
                400, "invalid_arguments", "Configuration ssh_config invalide."
            )
        cfg_source = raw_cfg
    else:
        cfg_source = body

    raw_port = cfg_source.get("port")
    port_val = 22 if raw_port is None or raw_port == "" else raw_port
    try:
        cfg = _validate_ssh_config(
            host=cfg_source.get("host"),
            port=port_val,
            user=cfg_source.get("user"),
            password=cfg_source.get("password", ""),
            private_key=cfg_source.get("private_key", ""),
            certificate=cfg_source.get("certificate", ""),
        )
    except ValueError as ve:
        return _sftp_error_response(400, "invalid_arguments", str(ve))

    if asyncssh is None:
        return JSONResponse(
            {
                "status": "error",
                "error_code": "asyncssh_unavailable",
                "error": "asyncssh non installé.",
            },
            status_code=503,
        )

    try:
        connect_kwargs = _build_asyncssh_connect_kwargs(cfg, None)
        conn = await asyncio.wait_for(
            asyncssh.connect(**connect_kwargs),
            timeout=SSH_PROBE_TIMEOUT_SEC,
        )
    except Exception as exc:
        perm_ssh = getattr(asyncssh, "PermissionDenied", None)
        if perm_ssh is not None and isinstance(exc, perm_ssh):
            return _sftp_error_response(
                403,
                "sftp_auth_failed",
                str(exc) or "Authentification SSH refusée.",
            )
        base_ssh = getattr(asyncssh, "Error", None)
        if (base_ssh is not None and isinstance(exc, base_ssh)) or isinstance(
            exc, (OSError, asyncio.TimeoutError)
        ):
            return _sftp_error_response(
                502,
                "ssh_connection_failed",
                (str(exc) or type(exc).__name__)[:200],
            )
        if isinstance(exc, ValueError):
            return _sftp_error_response(
                400,
                "invalid_arguments",
                str(exc) or "Paramètres SSH invalides.",
            )
        return _sftp_error_response(
            502,
            "ssh_connection_failed",
            (str(exc) or type(exc).__name__)[:200],
        )

    sftp_ok = False
    sftp_error: str | None = None
    ssh_ok = False
    ssh_error: str | None = None
    configured_shell = normalize_shell_profile(
        cfg_source.get("shell"), allow_auto=True, default=SSH_SHELL_DEFAULT
    )
    detected_shell: str | None = None

    try:
        # 1. Probe SFTP
        sftp = None
        try:
            sftp = await asyncio.wait_for(
                conn.start_sftp_client(),
                timeout=min(6.0, SSH_PROBE_TIMEOUT_SEC),
            )
            sftp_ok = True
            sftp_error = None
        except Exception as exc:
            sftp_ok = False
            sftp_error = (str(exc) or type(exc).__name__)[:200]
        finally:
            if sftp is not None:
                try:
                    exit_fn = getattr(sftp, "exit", None)
                    if callable(exit_fn):
                        res = exit_fn()
                        if asyncio.iscoroutine(res):
                            await res
                except Exception:
                    pass

        # 2. Probe Shell SSH (PTY)
        proc = None
        try:
            proc = await asyncio.wait_for(
                conn.create_process(term_type="xterm"),
                timeout=min(6.0, SSH_PROBE_TIMEOUT_SEC),
            )
            await asyncio.sleep(0.35)
            exit_status = getattr(proc, "exit_status", None)
            if exit_status is None:
                ssh_ok = True
                ssh_error = None
                if configured_shell != "auto":
                    detected_shell = configured_shell
                else:
                    banner_txt = ""
                    stdout_stream = getattr(proc, "stdout", None)
                    read_fn = getattr(stdout_stream, "read", None)
                    if callable(read_fn):
                        try:
                            raw_banner = read_fn(4096)
                            if inspect.isawaitable(raw_banner):
                                raw_banner = await asyncio.wait_for(
                                    raw_banner, timeout=0.25
                                )
                            if isinstance(raw_banner, bytes):
                                banner_txt = raw_banner.decode(
                                    "utf-8", errors="replace"
                                )
                            elif isinstance(raw_banner, str):
                                banner_txt = raw_banner
                        except Exception:
                            banner_txt = ""
                    if banner_txt.strip():
                        detected_shell = detect_shell_profile(banner_txt)
            else:
                ssh_ok = False
                ssh_error = f"Shell fermé immédiatement (code {exit_status})."
        except Exception as exc:
            ssh_ok = False
            ssh_error = (str(exc) or type(exc).__name__)[:200]
        finally:
            if proc is not None:
                try:
                    close_fn = getattr(proc, "close", None)
                    if callable(close_fn):
                        res = close_fn()
                        if asyncio.iscoroutine(res):
                            await res
                except Exception:
                    pass
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            wait_fn = getattr(conn, "wait_closed", None)
            if callable(wait_fn):
                res = wait_fn()
                if asyncio.iscoroutine(res):
                    await asyncio.wait_for(res, timeout=2.0)
        except Exception:
            pass

    return JSONResponse(
        {
            "status": "success",
            "ssh": ssh_ok,
            "sftp": sftp_ok,
            "ssh_error": ssh_error,
            "sftp_error": sftp_error,
            "shell": detected_shell,
            "checked_at": time.time(),
        },
        status_code=200,
    )


asgi_app = Starlette(
    routes=[
        WebSocketRoute("/api/terminals/{session_id}", ws_terminal_endpoint),
        Route("/api/terminals/{session_id}/exec", api_exec_terminal_endpoint, methods=["POST"]),
        Route("/api/ssh/probe", api_ssh_probe, methods=["POST"]),
        Route("/api/sftp/connect", api_sftp_connect, methods=["POST"]),
        Route("/api/sftp/{sftp_sid}", api_sftp_close, methods=["DELETE"]),
        Route("/api/sftp/{sftp_sid}/list", api_sftp_list, methods=["POST"]),
        Route("/api/sftp/{sftp_sid}/stat", api_sftp_stat, methods=["POST"]),
        Route("/api/sftp/{sftp_sid}/mkdir", api_sftp_mkdir, methods=["POST"]),
        Route(
            "/api/sftp/{sftp_sid}/rename",
            api_sftp_rename,
            methods=["POST"],
        ),
        Route(
            "/api/sftp/{sftp_sid}/delete",
            api_sftp_delete,
            methods=["POST"],
        ),
        Route(
            "/api/sftp/{sftp_sid}/download",
            api_sftp_download,
            methods=["GET"],
        ),
        Route(
            "/api/sftp/{sftp_sid}/upload",
            api_sftp_upload,
            methods=["PUT"],
        ),
        Mount("/", app=WSGIMiddleware(app)),
    ]
)


if __name__ == '__main__':
    uvicorn.run(asgi_app, host='0.0.0.0', port=5000)
