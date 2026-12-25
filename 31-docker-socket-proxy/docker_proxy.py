# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO DOCKER SOCKET PROXY (L7 ALLOWLIST)
VERSION : 6.56.1.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.56.1.1: Création du proxy HTTP/1.1 L7 Deny-by-Default pour le socket Docker (zéro /exec, zéro /containers/create).

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
import re
import signal
from typing import Awaitable, Callable
from urllib.parse import quote, unquote, urlsplit

DEFAULT_LISTEN_HOST = "0.0.0.0"
DEFAULT_LISTEN_PORT = 2375
DEFAULT_SOCKET_PATH = "/var/run/docker.sock"

MAX_HEADER_LINE_BYTES = 16 * 1024
MAX_HEADER_COUNT = 128
MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MiB
STREAM_CHUNK_SIZE = 64 * 1024
LOOKUP_TIMEOUT_SECONDS = 5.0
UPSTREAM_CONNECT_TIMEOUT_SECONDS = 5.0

FORBIDDEN_JSON_BODY = b'{"message": "Forbidden by echo-socket-proxy policy"}'
NOT_FOUND_JSON_BODY = b'{"message": "Container not found"}'
BAD_REQUEST_JSON_BODY = b'{"message": "Bad request rejected by echo-socket-proxy"}'
PAYLOAD_TOO_LARGE_JSON_BODY = b'{"message": "Request body too large"}'
UPSTREAM_ERROR_JSON_BODY = b'{"message": "Upstream Docker daemon error"}'

_API_VERSION_PREFIX_RE = re.compile(r"^/v\d+\.\d+(?=/|$)")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_FORBIDDEN_RAW_ENCODINGS = ("%2e", "%2f", "%5c")

_GET_STATIC_PATTERNS = (
    re.compile(r"^/_ping$"),
    re.compile(r"^/version$"),
    re.compile(r"^/containers/json$"),
    re.compile(r"^/system/df$"),
    re.compile(r"^/containers/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})/json$"),
    re.compile(r"^/containers/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})/stats$"),
)
_GET_LOGS_RE = re.compile(r"^/containers/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})/logs$")

_POST_STATIC_PATTERNS = (
    re.compile(r"^/images/prune$"),
    re.compile(r"^/build/prune$"),
)
_POST_LIFECYCLE_RE = re.compile(
    r"^/containers/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})/(start|stop|restart)$"
)

_HOP_BY_HOP_REQUEST_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-connection",
    "transfer-encoding",
    "upgrade",
    "te",
    "http2-settings",
})
_HOP_BY_HOP_RESPONSE_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-connection",
    "upgrade",
})

_STATUS_PHRASES = {
    400: "Bad Request",
    403: "Forbidden",
    404: "Not Found",
    413: "Payload Too Large",
    502: "Bad Gateway",
}

UpstreamConnector = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    status_code: int = 200
    reason: str = "allow"
    normalized_path: str = "/"
    container_ref: str | None = None
    lookup_mode: str | None = None
    content_length: int = 0


def _contains_forbidden_path_pattern(raw_path: str, decoded_path: str) -> bool:
    if _CONTROL_CHAR_RE.search(raw_path) or _CONTROL_CHAR_RE.search(decoded_path):
        return True
    raw_lower = raw_path.lower()
    if any(token in raw_lower for token in _FORBIDDEN_RAW_ENCODINGS):
        return True
    if "\\" in raw_path or "\\" in decoded_path:
        return True
    if "//" in raw_path or "//" in decoded_path:
        return True
    if ".." in raw_path or ".." in decoded_path:
        return True
    # Garde anti-double-encodage (ex: %252e%252e).
    double_decoded = unquote(decoded_path)
    if (
        _CONTROL_CHAR_RE.search(double_decoded)
        or "\\" in double_decoded
        or "//" in double_decoded
        or ".." in double_decoded
    ):
        return True
    return False


def normalize_and_validate_path(raw_target: str) -> tuple[bool, str, str]:
    """Valide la cible HTTP brute et retourne (ok, normalized_path, raw_query)."""
    if not raw_target or not raw_target.startswith("/") or _CONTROL_CHAR_RE.search(raw_target):
        return False, raw_target or "/", ""
    parts = urlsplit(raw_target)
    if parts.scheme or parts.netloc:
        return False, raw_target, ""
    raw_path = parts.path
    decoded_path = unquote(raw_path)
    if _contains_forbidden_path_pattern(raw_path, decoded_path):
        return False, decoded_path, parts.query
    normalized = _API_VERSION_PREFIX_RE.sub("", decoded_path)
    if not normalized:
        normalized = "/"
    return True, normalized, parts.query


def _validate_request_headers(
    method: str,
    headers: list[tuple[str, str]],
) -> tuple[int | None, str, int]:
    """Valide les en-têtes critiques contre le HTTP smuggling. Retourne (error_code, reason, content_length)."""
    cl_values: list[str] = []
    has_transfer_encoding = False
    for name, value in headers:
        low = name.lower()
        if low == "content-length":
            cl_values.append(value.strip())
        elif low == "transfer-encoding":
            has_transfer_encoding = True

    if len(cl_values) > 1:
        return 400, "duplicate_content_length", 0

    if method == "POST" and has_transfer_encoding:
        return 400, "transfer_encoding_not_allowed_on_post", 0

    content_length = 0
    if cl_values:
        raw_cl = cl_values[0]
        if not raw_cl.isdigit():
            return 400, "invalid_content_length", 0
        content_length = int(raw_cl)
        if content_length > MAX_REQUEST_BODY_BYTES:
            return 413, "request_body_too_large", 0

    return None, "ok", content_length


def evaluate_policy(
    method: str,
    raw_target: str,
    headers: list[tuple[str, str]] | None = None,
) -> PolicyDecision:
    """Évalue la politique L7 deny-by-default de manière pure (sans I/O)."""
    ok, normalized_path, _ = normalize_and_validate_path(raw_target)
    if not ok:
        return PolicyDecision(
            allowed=False,
            status_code=403,
            reason="invalid_or_traversal_path",
            normalized_path=normalized_path,
        )

    content_length = 0
    if headers is not None:
        err_code, err_reason, content_length = _validate_request_headers(method, headers)
        if err_code is not None:
            return PolicyDecision(
                allowed=False,
                status_code=err_code,
                reason=err_reason,
                normalized_path=normalized_path,
            )

    if method == "GET":
        for pat in _GET_STATIC_PATTERNS:
            if pat.match(normalized_path):
                return PolicyDecision(
                    allowed=True,
                    normalized_path=normalized_path,
                    content_length=content_length,
                )
        match_logs = _GET_LOGS_RE.match(normalized_path)
        if match_logs:
            return PolicyDecision(
                allowed=True,
                normalized_path=normalized_path,
                container_ref=match_logs.group(1),
                lookup_mode="logs_bunkerweb_only",
                content_length=content_length,
            )
    elif method == "POST":
        for pat in _POST_STATIC_PATTERNS:
            if pat.match(normalized_path):
                return PolicyDecision(
                    allowed=True,
                    normalized_path=normalized_path,
                    content_length=content_length,
                )
        match_life = _POST_LIFECYCLE_RE.match(normalized_path)
        if match_life:
            return PolicyDecision(
                allowed=True,
                normalized_path=normalized_path,
                container_ref=match_life.group(1),
                lookup_mode="lifecycle_echo_stack",
                content_length=content_length,
            )

    return PolicyDecision(
        allowed=False,
        status_code=403,
        reason="route_not_allowlisted",
        normalized_path=normalized_path,
    )


def is_container_name_allowed(raw_name: str, lookup_mode: str) -> bool:
    """Vérifie le nom canonique résolu d'un conteneur selon le mode de politique."""
    canonical = raw_name.lstrip("/")
    if not canonical:
        return False
    if lookup_mode == "logs_bunkerweb_only":
        return canonical == "bunkerweb"
    if lookup_mode == "lifecycle_echo_stack":
        return (
            (canonical.startswith("echo-") or canonical == "bunkerweb" or canonical.startswith("bw-"))
            and canonical != "echo-socket-proxy"
        )
    return False


def _log_decision(allowed: bool, method: str, path: str) -> None:
    verdict = "ALLOW" if allowed else "DENY"
    print(f"[ECHO-SOCKET-PROXY] {verdict} {method} {path}", flush=True)


async def _send_json_response(
    writer: asyncio.StreamWriter,
    status_code: int,
    body: bytes,
) -> None:
    phrase = _STATUS_PHRASES.get(status_code, "Error")
    head = (
        f"HTTP/1.1 {status_code} {phrase}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")
    writer.write(head + body)
    await writer.drain()


def _error_body_for_status(status_code: int) -> bytes:
    if status_code == 400:
        return BAD_REQUEST_JSON_BODY
    if status_code == 404:
        return NOT_FOUND_JSON_BODY
    if status_code == 413:
        return PAYLOAD_TOO_LARGE_JSON_BODY
    if status_code == 502:
        return UPSTREAM_ERROR_JSON_BODY
    return FORBIDDEN_JSON_BODY


async def _read_http_head(
    reader: asyncio.StreamReader,
) -> tuple[str, list[tuple[str, str]]] | None:
    raw_start = await asyncio.wait_for(reader.readline(), timeout=30.0)
    if not raw_start or len(raw_start) > MAX_HEADER_LINE_BYTES:
        return None
    start_line = raw_start.decode("latin-1").rstrip("\r\n")
    if not start_line:
        return None

    headers: list[tuple[str, str]] = []
    for _ in range(MAX_HEADER_COUNT):
        raw_line = await asyncio.wait_for(reader.readline(), timeout=30.0)
        if not raw_line or len(raw_line) > MAX_HEADER_LINE_BYTES:
            return None
        line = raw_line.decode("latin-1").rstrip("\r\n")
        if not line:
            return start_line, headers
        if ":" not in line:
            return None
        name, value = line.split(":", 1)
        headers.append((name.strip(), value.strip()))
    return None


async def _read_chunked_body(reader: asyncio.StreamReader, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        size_line = await reader.readline()
        if not size_line:
            break
        size_token = size_line.decode("latin-1").strip().split(";", 1)[0]
        chunk_size = int(size_token, 16)
        if chunk_size == 0:
            # Consommer les éventuels trailers jusqu'à la ligne vide finale.
            while True:
                trailer = await reader.readline()
                if not trailer or trailer in (b"\r\n", b"\n"):
                    break
            break
        total += chunk_size
        if total > max_bytes:
            raise ValueError("lookup response too large")
        chunks.append(await reader.readexactly(chunk_size))
        await reader.readline()
    return b"".join(chunks)


async def _resolve_container_name(
    connector: UpstreamConnector,
    container_ref: str,
) -> tuple[int, str | None]:
    """Interroge GET /containers/{ref}/json sur le daemon Docker pour résoudre le nom canonique."""
    up_reader: asyncio.StreamReader | None = None
    up_writer: asyncio.StreamWriter | None = None
    try:
        up_reader, up_writer = await asyncio.wait_for(
            connector(),
            timeout=UPSTREAM_CONNECT_TIMEOUT_SECONDS,
        )
        encoded_ref = quote(container_ref, safe="")
        req = (
            f"GET /containers/{encoded_ref}/json HTTP/1.1\r\n"
            "Host: docker\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        up_writer.write(req)
        await up_writer.drain()

        head = await asyncio.wait_for(_read_http_head(up_reader), timeout=LOOKUP_TIMEOUT_SECONDS)
        if head is None:
            return 502, None
        status_line, resp_headers = head
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or not parts[1].isdigit():
            return 502, None
        status_code = int(parts[1])
        if status_code == 404:
            return 404, None
        if status_code != 200:
            return 502, None

        is_chunked = False
        content_length: int | None = None
        for h_name, h_val in resp_headers:
            low = h_name.lower()
            if low == "transfer-encoding" and "chunked" in h_val.lower():
                is_chunked = True
            elif low == "content-length" and h_val.strip().isdigit():
                content_length = int(h_val.strip())

        if is_chunked:
            body = await asyncio.wait_for(
                _read_chunked_body(up_reader, MAX_REQUEST_BODY_BYTES),
                timeout=LOOKUP_TIMEOUT_SECONDS,
            )
        elif content_length is not None:
            if content_length > MAX_REQUEST_BODY_BYTES:
                return 502, None
            body = await asyncio.wait_for(
                up_reader.readexactly(content_length),
                timeout=LOOKUP_TIMEOUT_SECONDS,
            )
        else:
            body = await asyncio.wait_for(
                up_reader.read(MAX_REQUEST_BODY_BYTES + 1),
                timeout=LOOKUP_TIMEOUT_SECONDS,
            )
            if len(body) > MAX_REQUEST_BODY_BYTES:
                return 502, None

        payload = json.loads(body.decode("utf-8"))
        name = payload.get("Name")
        if not isinstance(name, str) or not name:
            return 502, None
        return 200, name
    except Exception:
        return 502, None
    finally:
        if up_writer is not None:
            up_writer.close()
            try:
                await up_writer.wait_closed()
            except Exception:
                pass


def _rewrite_request_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    filtered = [
        (name, value)
        for name, value in headers
        if name.lower() not in _HOP_BY_HOP_REQUEST_HEADERS
    ]
    filtered.append(("Connection", "close"))
    return filtered


def _rewrite_response_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    filtered = [
        (name, value)
        for name, value in headers
        if name.lower() not in _HOP_BY_HOP_RESPONSE_HEADERS
    ]
    filtered.append(("Connection", "close"))
    return filtered


def _serialize_http_head(start_line: str, headers: list[tuple[str, str]]) -> bytes:
    lines = [start_line]
    for name, value in headers:
        lines.append(f"{name}: {value}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


async def _relay_request(
    connector: UpstreamConnector,
    method: str,
    raw_target: str,
    req_headers: list[tuple[str, str]],
    req_body: bytes,
    client_writer: asyncio.StreamWriter,
) -> bool:
    """Relaye une requête HTTP/1.1 autorisée vers l'upstream avec Connection: close."""
    up_reader: asyncio.StreamReader | None = None
    up_writer: asyncio.StreamWriter | None = None
    try:
        up_reader, up_writer = await asyncio.wait_for(
            connector(),
            timeout=UPSTREAM_CONNECT_TIMEOUT_SECONDS,
        )
        out_headers = _rewrite_request_headers(req_headers)
        head_bytes = _serialize_http_head(f"{method} {raw_target} HTTP/1.1", out_headers)
        up_writer.write(head_bytes)
        if req_body:
            up_writer.write(req_body)
        await up_writer.drain()

        resp_head = await _read_http_head(up_reader)
        if resp_head is None:
            return False
        status_line, resp_headers = resp_head
        out_resp_headers = _rewrite_response_headers(resp_headers)
        client_writer.write(_serialize_http_head(status_line, out_resp_headers))
        await client_writer.drain()

        while True:
            chunk = await up_reader.read(STREAM_CHUNK_SIZE)
            if not chunk:
                break
            client_writer.write(chunk)
            await client_writer.drain()
        return True
    except (ConnectionError, OSError, asyncio.TimeoutError):
        return False
    finally:
        if up_writer is not None:
            up_writer.close()
            try:
                await up_writer.wait_closed()
            except Exception:
                pass


class DockerSocketProxy:
    """Serveur HTTP/1.1 asyncio appliquant une allowlist L7 stricte devant le socket Docker."""

    def __init__(
        self,
        socket_path: str = DEFAULT_SOCKET_PATH,
        upstream_connector: UpstreamConnector | None = None,
    ) -> None:
        self.socket_path = socket_path
        self.upstream_connector: UpstreamConnector = (
            upstream_connector
            if upstream_connector is not None
            else self._default_unix_connector
        )

    async def _default_unix_connector(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        return await asyncio.open_unix_connection(self.socket_path)

    async def handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        method = "UNKNOWN"
        display_path = "/"
        try:
            head = await _read_http_head(reader)
            if head is None:
                await _send_json_response(writer, 400, BAD_REQUEST_JSON_BODY)
                return
            request_line, headers = head
            parts = request_line.split(" ")
            if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
                await _send_json_response(writer, 400, BAD_REQUEST_JSON_BODY)
                return

            method, raw_target, _ = parts
            display_path = urlsplit(raw_target).path or "/"

            decision = evaluate_policy(method, raw_target, headers)
            display_path = decision.normalized_path
            if not decision.allowed:
                _log_decision(False, method, display_path)
                await _send_json_response(
                    writer,
                    decision.status_code,
                    _error_body_for_status(decision.status_code),
                )
                return

            if decision.lookup_mode and decision.container_ref:
                lookup_status, container_name = await _resolve_container_name(
                    self.upstream_connector,
                    decision.container_ref,
                )
                if lookup_status != 200 or not container_name:
                    _log_decision(False, method, display_path)
                    await _send_json_response(
                        writer,
                        lookup_status,
                        _error_body_for_status(lookup_status),
                    )
                    return
                if not is_container_name_allowed(container_name, decision.lookup_mode):
                    _log_decision(False, method, display_path)
                    await _send_json_response(writer, 403, FORBIDDEN_JSON_BODY)
                    return

            req_body = b""
            if decision.content_length > 0:
                try:
                    req_body = await asyncio.wait_for(
                        reader.readexactly(decision.content_length),
                        timeout=30.0,
                    )
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    _log_decision(False, method, display_path)
                    await _send_json_response(writer, 400, BAD_REQUEST_JSON_BODY)
                    return

            _log_decision(True, method, display_path)
            relayed = await _relay_request(
                self.upstream_connector,
                method,
                raw_target,
                headers,
                req_body,
                writer,
            )
            if not relayed:
                try:
                    await _send_json_response(writer, 502, UPSTREAM_ERROR_JSON_BODY)
                except (ConnectionError, OSError):
                    pass
        except Exception:
            _log_decision(False, method, display_path)
            try:
                await _send_json_response(writer, 502, UPSTREAM_ERROR_JSON_BODY)
            except (ConnectionError, OSError):
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


async def run_proxy(
    host: str = DEFAULT_LISTEN_HOST,
    port: int = DEFAULT_LISTEN_PORT,
    socket_path: str = DEFAULT_SOCKET_PATH,
    upstream_connector: UpstreamConnector | None = None,
) -> None:
    proxy = DockerSocketProxy(socket_path=socket_path, upstream_connector=upstream_connector)
    server = await asyncio.start_server(proxy.handle_client, host=host, port=port)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, AttributeError, RuntimeError):
            pass

    print(
        f"[ECHO-SOCKET-PROXY] Listening on {host}:{port} -> {socket_path}",
        flush=True,
    )
    async with server:
        await stop_event.wait()


def main() -> None:
    host = os.environ.get("PROXY_LISTEN_HOST", DEFAULT_LISTEN_HOST)
    port = int(os.environ.get("PROXY_LISTEN_PORT", str(DEFAULT_LISTEN_PORT)))
    socket_path = os.environ.get("DOCKER_SOCKET_PATH", DEFAULT_SOCKET_PATH)
    try:
        asyncio.run(run_proxy(host=host, port=port, socket_path=socket_path))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
