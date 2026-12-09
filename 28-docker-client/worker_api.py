# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO CLIENT WORKER API
VERSION : 6.41.12.1
AUTEUR : Wilfried BARNAVON
DATE MAJ : 2026-11-29

================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.41.12.1: Extension _TERMINAL_SIGNAL_MAP à 23 touches et support signal_repeat (1..100) sur /api/terminals/<id>/input.
# 6.29.0.1: Définition de HOME dans le répertoire temporaire de session pour exécution read_only.
# 6.28.0.1: Création du worker client SSH dédié sur echo-client (mode='ssh', préfixe ssht_, PTY WebSocket /api/terminals et exec OSC 777).

import asyncio
import errno
import json
import logging
import logging.config
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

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

TERMINAL_SESSION_PREFIX_SSH = getattr(_echo_constants, "TERMINAL_SESSION_PREFIX_SSH", "ssht_")

from flask import Flask, jsonify, request  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.middleware.wsgi import WSGIMiddleware  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402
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

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])")
_SSH_IDENT_RE = re.compile(r"^[A-Za-z0-9._:@-]+$")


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


def _prepare_ssh_auth(
    ssh_tmp_dir: str,
    host: str,
    port: int,
    user: str,
    password: str = "",
    private_key: str = "",
    certificate: str = "",
) -> tuple[list[str], dict[str, str]]:
    """Valide et prépare les fichiers temporaires (0600), known_hosts éphémère, env et commande ssh."""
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
    cert_clean = str(certificate or "").replace("\\n", "\n").replace("\r\n", "\n").replace("\r", "\n").strip()
    has_key = bool(key_str.strip())
    has_password = bool(pass_str)

    if cert_clean and not has_key:
        raise ValueError("Un certificat SSH nécessite une clé privée associée (private_key).")
    if not has_key and not has_password:
        raise ValueError("Authentification SSH requise : private_key ou password manquant.")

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

        ssh_host = str(self.ssh_config.get("host") or "").strip()
        ssh_user = str(self.ssh_config.get("user") or "").strip()
        try:
            ssh_port = int(self.ssh_config.get("port") or 22)
        except (TypeError, ValueError):
            ssh_port = 22
        self.target = f"{ssh_user}@{ssh_host}:{ssh_port}"
        # Sécurité SSH : verrou agent imposé à l'ouverture
        self.agent_locked = True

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
        cleaned = _strip_ansi_and_cr(decoded)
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
            "version": "6.28.0.1",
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
    raw_locked = req_json.get("agent_locked")
    agent_locked = bool(raw_locked) if raw_locked is not None else None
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
            agent_locked=agent_locked,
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
            if init_data.get("chat_id"):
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
                            if c_id:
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
    finally:
        with session.lock:
            session.exec_in_progress = False
            session.last_activity_at = time.time()


asgi_app = Starlette(
    routes=[
        WebSocketRoute("/api/terminals/{session_id}", ws_terminal_endpoint),
        Route("/api/terminals/{session_id}/exec", api_exec_terminal_endpoint, methods=["POST"]),
        Mount("/", app=WSGIMiddleware(app)),
    ]
)


if __name__ == '__main__':
    uvicorn.run(asgi_app, host='0.0.0.0', port=5000)
