# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# VERSION : 6.55.1.1
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.55.1.1: Allowlist env SSOT (_build_stdio_base_env) pour sous-processus Stdio MCP et blocage des overrides d'injection runtime sur stdio_mcp.
# 6.43.4.1: Résolution récursive des tickets echo-stage:// (path/b64/text) et purge garantie en finally.  # noqa: E501
# 6.26.9.1: Auto-purge par inactivité (3600s) sur mcp_ephemeral via echo_constants et factorisation éviction/RPC.
# 6.26.7.1: Support args CLI shlex.split, isolation cache par account_id et copie défensive headers.
# 6.26.5.1: Durcissement stdio_mcp (args/env JSON) et remote_mcp (transport/headers JSON, User-Agent Broker).

import asyncio
import json
import httpx
import os
import shlex
import hashlib
import logging
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Optional
from mcp.client.stdio import stdio_client, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.client.session import ClientSession

from core.security import user_id_var, chat_id_var
from core.stage_files import cleanup_stage_ticket, resolve_stage_tickets_in_args
from modules.m5_providers import AuthRequiredError, get_service_provider

for _libs_dir in (
    "/app/echo_libs",
    str(Path(__file__).resolve().parents[2] / "14-owui-libs"),
):
    if os.path.isdir(_libs_dir) and _libs_dir not in sys.path:
        sys.path.insert(0, _libs_dir)

try:
    from echo_constants import (  # noqa: E402
        MCP_EPHEMERAL_IDLE_TTL_SEC,
        MCP_SESSION_START_TIMEOUT_SEC,
        MCP_SESSION_CLOSE_TIMEOUT_SEC,
        MCP_TOOL_CALL_TIMEOUT_SEC,
    )
except ImportError:
    MCP_EPHEMERAL_IDLE_TTL_SEC = 3600.0
    MCP_SESSION_START_TIMEOUT_SEC = 60
    MCP_SESSION_CLOSE_TIMEOUT_SEC = 15
    MCP_TOOL_CALL_TIMEOUT_SEC = 55

logger = logging.getLogger(__name__)

_STDIO_BASE_ENV_KEYS = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TZ", "TERM",
    "TMPDIR", "TMP", "TEMP",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "NODE_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "UV_CACHE_DIR", "UV_TOOL_DIR", "UV_PYTHON_INSTALL_DIR",
    "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED",
})
_STDIO_BASE_ENV_PREFIXES = ("LC_", "NPM_CONFIG_", "npm_config_", "UV_")
# HOME volontairement non bloqué : certains serveurs MCP tiers stockent leur config sous $HOME.
_STDIO_BLOCKED_OVERRIDE_KEYS = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT",
    "NODE_OPTIONS", "PYTHONPATH", "PYTHONSTARTUP",
    "BASH_ENV", "ENV", "PATH", "IFS",
    "GIT_SSH_COMMAND", "GIT_EXEC_PATH",
})


def _build_stdio_base_env() -> dict[str, str]:
    """Construit un environnement minimal allowlisté pour les sous-processus Stdio MCP."""
    return {
        k: v for k, v in os.environ.items()
        if k in _STDIO_BASE_ENV_KEYS or k.startswith(_STDIO_BASE_ENV_PREFIXES)
    }


class TolerantClientSession(ClientSession):
    """ClientSession mcp 2.x tolérante aux schémas de sortie imprécis des serveurs tiers.

    `call_tool` appelle `self.validate_tool_result` (nom public en mcp 2.x). La surcharge
    journalise l'écart (RuntimeError uniquement) et laisse le résultat atteindre le LLM.
    """

    async def validate_tool_result(self, name, result):
        try:
            await super().validate_tool_result(name, result)
        except RuntimeError as val_err:
            logger.warning(f"Validation tolérée du schéma de sortie pour l'outil '{name}' : {val_err}")


# Délais (s) : démarrage d'un serveur stdio (npx/uvx peuvent télécharger) et fermeture propre
MCP_SESSION_START_TIMEOUT = MCP_SESSION_START_TIMEOUT_SEC
MCP_SESSION_CLOSE_TIMEOUT = MCP_SESSION_CLOSE_TIMEOUT_SEC
MCP_TOOL_CALL_TIMEOUT = MCP_TOOL_CALL_TIMEOUT_SEC


def _unwrap(exc: BaseException) -> BaseException:
    """Déroule les ExceptionGroup à exception unique (TaskGroup AnyIO) jusqu'à l'erreur réelle."""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


class _SessionHolder:
    """Possède le cycle de vie d'une session MCP dans UNE tâche asyncio dédiée.

    AnyIO exige que les cancel scopes (stdio_client, ClientSession) soient quittés par la
    tâche qui les a ouverts. Les requêtes HTTP du broker sont des tâches distinctes : la pile
    ne peut donc pas être fermée depuis une requête. La tâche propriétaire ouvre, attend le
    signal d'arrêt, puis ferme dans le même contexte. Les appels d'outils, eux, peuvent être
    émis depuis n'importe quelle tâche.
    """

    def __init__(
        self,
        opener,
        cred_hash: str,
        cache_key: str = "",
        idle_ttl: Optional[float] = None,
    ):
        self._opener = opener
        self.cred_hash = cred_hash
        self.cache_key = cache_key
        self.idle_ttl = idle_ttl
        self.session = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._error = None
        self._task = None
        self._last_used = time.monotonic()
        self._in_flight = 0

    def touch(self) -> None:
        self._last_used = time.monotonic()

    def begin_call(self) -> None:
        self._in_flight += 1
        self._last_used = time.monotonic()

    def end_call(self) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        self._last_used = time.monotonic()

    async def _wait_until_stop_or_idle(self) -> None:
        if self.idle_ttl is None or self.idle_ttl <= 0:
            await self._stop.wait()
            return

        while not self._stop.is_set():
            if self._in_flight > 0:
                wait_timeout = self.idle_ttl
            else:
                wait_timeout = (
                    self.idle_ttl - (time.monotonic() - self._last_used)
                )
                if wait_timeout <= 0:
                    self.session = None
                    _remove_holder_from_cache(
                        self.cache_key, expected_holder=self
                    )
                    break
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait_timeout)
            except asyncio.TimeoutError:
                continue

    async def _run(self):
        try:
            async with AsyncExitStack() as stack:
                read_stream, write_stream = await self._opener(stack)
                session = await stack.enter_async_context(TolerantClientSession(read_stream, write_stream))
                await session.initialize()
                self.session = session
                self._ready.set()
                await self._wait_until_stop_or_idle()
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # noqa: BLE001 - transmis tel quel à la requête appelante
            self._error = _unwrap(e)
        finally:
            self.session = None
            _remove_holder_from_cache(self.cache_key, expected_holder=self)
            self._ready.set()  # débloque start() quel que soit le résultat

    async def start(self):
        self._task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=MCP_SESSION_START_TIMEOUT)
        except asyncio.TimeoutError:
            # Session jamais prête : pas d'arrêt « propre » à attendre, annulation directe
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            raise TimeoutError(f"Démarrage du serveur MCP > {MCP_SESSION_START_TIMEOUT}s")
        if self._error is not None:
            raise self._error  # type d'origine conservé (AuthRequiredError, ValueError...)

    async def close(self):
        self._stop.set()
        if self._task is None:
            return
        try:
            await asyncio.wait_for(self._task, timeout=MCP_SESSION_CLOSE_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Fermeture de session MCP : {e!r}")
            self._task.cancel()


def _dump(result) -> dict:
    """Sérialise un résultat MCP au format du protocole (camelCase : isError, structuredContent...)."""
    return result.model_dump(by_alias=True, mode="json", exclude_none=True)


# Cache des sessions actives : cache_key -> _SessionHolder
_SESSIONS = {}
_SESSION_LOCKS: dict[str, asyncio.Lock] = {}


def _get_session_lock(cache_key: str) -> asyncio.Lock:
    lock = _SESSION_LOCKS.get(cache_key)
    if lock is None:
        lock = asyncio.Lock()
        _SESSION_LOCKS[cache_key] = lock
    return lock


def _remove_holder_from_cache(
    cache_key: str,
    expected_holder: Optional[_SessionHolder] = None,
) -> Optional[_SessionHolder]:
    """Retire atomiquement le holder et purge son verrou s'il est libre."""
    if not cache_key:
        return None
    holder = _SESSIONS.get(cache_key)
    if holder is None:
        return None
    if expected_holder is not None and holder is not expected_holder:
        return None
    _SESSIONS.pop(cache_key, None)
    lock = _SESSION_LOCKS.get(cache_key)
    if lock is not None and not lock.locked():
        _SESSION_LOCKS.pop(cache_key, None)
    return holder


async def _evict_session(
    cache_key: str,
    expected_holder: Optional[_SessionHolder] = None,
) -> None:
    """Évince une session sous verrou, ferme le holder et purge le verrou."""
    async with _get_session_lock(cache_key):
        holder = _remove_holder_from_cache(
            cache_key, expected_holder=expected_holder
        )
    if holder is not None:
        try:
            await asyncio.shield(holder.close())
        except BaseException:
            pass
    lock = _SESSION_LOCKS.get(cache_key)
    if cache_key not in _SESSIONS and lock is not None and not lock.locked():
        _SESSION_LOCKS.pop(cache_key, None)


def _build_cache_key(
    user_id: str,
    service: str,
    credentials_str: str,
    account_id: Optional[str] = None,
) -> tuple[str, str]:
    safe_acc = (str(account_id).strip() if account_id else "") or "default"
    cred_hash = hashlib.md5((credentials_str or "").encode()).hexdigest()
    return f"{user_id}_{service}_{safe_acc}_{cred_hash[:12]}", cred_hash


def _parse_and_validate_credentials(service: str, credentials_str: str) -> tuple[dict, dict]:
    """Valide le schéma du service, parse les credentials JSON et vérifie les champs requis."""
    from server import SERVICE_SCHEMAS
    schema_def = SERVICE_SCHEMAS.get(service, {})
    category = schema_def.get("category")

    if not category:
        raise ValueError(f"Type MCP non supporté ou alias inconnu : {service}")

    credentials = {}
    if credentials_str:
        try:
            credentials = json.loads(credentials_str)
        except Exception:
            credentials = {"OAUTH2_TOKEN": credentials_str}

    if category == "mcp_resident":
        required_fields = [
            f["id"] for f in schema_def.get("fields", [])
            if f.get("required") is True
        ]
        missing_fields = [
            fid for fid in required_fields
            if not credentials.get(fid) and not os.environ.get(fid)
        ]
        if missing_fields:
            raise AuthRequiredError(
                f"Variables obligatoires manquantes dans l'Identity Vault pour '{service}' : "
                f"{', '.join(missing_fields)}."
            )

    return schema_def, credentials


async def _open_transport(
    stack: AsyncExitStack,
    user_id: str,
    service: str,
    credentials_str: str,
    cache_key: Optional[str] = None,
):
    """Ouvre le transport MCP (stdio résident/éphémère, SSE, streamable HTTP) dans `stack`.

    Retourne (read_stream, write_stream). Corps identique à la v1.14 (déplacé, non modifié).
    """
    schema_def, credentials = _parse_and_validate_credentials(service, credentials_str)
    category = schema_def.get("category")

    if category in ("mcp_resident", "mcp_ephemeral"):
        if category == "mcp_resident":
            command = schema_def.get("command")
            if not command:
                raise ValueError(f"Commande manquante dans le schéma pour {service}")

            args = schema_def.get("args", [])
            env = _build_stdio_base_env()
            env.update({str(k): str(v) for k, v in credentials.items()})

            provider = get_service_provider(service)
            await provider.prepare_env(stack, user_id, credentials, env, cache_key=cache_key)
        else:  # mcp_ephemeral
            command = str(credentials.get("command") or "").strip()
            if not command:
                raise ValueError("Commande manquante pour exécution Stdio (ephemeral).")

            args_raw = credentials.get("args", "[]")
            if isinstance(args_raw, str):
                stripped = args_raw.strip()
                if not stripped:
                    parsed_args = []
                elif stripped.startswith("["):
                    try:
                        parsed_args = json.loads(stripped)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            "Le champ 'args' de stdio_mcp doit être un tableau JSON valide "
                            '(ex: ["-y", "@modelcontextprotocol/server-fetch"]).'
                        ) from exc
                else:
                    try:
                        parsed_args = shlex.split(stripped, posix=True)
                    except ValueError as exc:
                        raise ValueError(
                            "Arguments CLI stdio_mcp invalides (guillemets non fermés)."
                        ) from exc
            else:
                parsed_args = args_raw

            if not isinstance(parsed_args, list):
                raise ValueError(
                    "Le champ 'args' de stdio_mcp doit être un tableau JSON valide "
                    '(ex: ["-y", "@modelcontextprotocol/server-fetch"]).'
                )
            args = [str(a) for a in parsed_args]

            env_raw = credentials.get("env", "")
            if isinstance(env_raw, str):
                if env_raw.strip():
                    try:
                        parsed_env = json.loads(env_raw)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            "Le champ 'env' de stdio_mcp doit être un objet JSON valide "
                            '(ex: {"API_KEY": "..."}).'
                        ) from exc
                else:
                    parsed_env = {}
            else:
                parsed_env = env_raw

            if not isinstance(parsed_env, dict):
                raise ValueError(
                    "Le champ 'env' de stdio_mcp doit être un objet JSON valide "
                    '(ex: {"API_KEY": "..."}).'
                )

            env = _build_stdio_base_env()
            blocked = sorted(
                str(k).strip() for k in parsed_env
                if str(k).strip().upper() in _STDIO_BLOCKED_OVERRIDE_KEYS
            )
            if blocked:
                raise ValueError(
                    f"Variables d'environnement interdites pour stdio_mcp : {', '.join(blocked)}."
                )
            env.update({
                str(k).strip(): str(v)
                for k, v in parsed_env.items()
                if v is not None and str(k).strip()
            })

        server_params = StdioServerParameters(command=command, args=args, env=env)
        stdio_transport = await stack.enter_async_context(stdio_client(server_params))
        read_stream, write_stream = stdio_transport

    elif category == "mcp_remote":
        url = credentials.get("url")
        if not url:
            raise ValueError("URL manquante pour le serveur distant.")

        raw_transport = str(credentials.get("transport") or "").strip().lower()
        transport_type = raw_transport or "sse"
        if transport_type not in ("sse", "streamable_http"):
            raise ValueError(
                f"Type de transport MCP invalide '{transport_type}' "
                "(attendu : 'sse' ou 'streamable_http')."
            )

        headers_raw = credentials.get("headers", "")
        if isinstance(headers_raw, str):
            if headers_raw.strip():
                try:
                    headers = json.loads(headers_raw)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "Le champ 'headers' de remote_mcp doit être un objet JSON valide "
                        '(ex: {"Authorization": "Bearer XXX"}).'
                    ) from exc
            else:
                headers = {}
        else:
            headers = headers_raw

        if not isinstance(headers, dict):
            raise ValueError(
                "Le champ 'headers' de remote_mcp doit être un objet JSON valide "
                '(ex: {"Authorization": "Bearer XXX"}).'
            )

        headers = {str(k): str(v) for k, v in headers.items() if v is not None and str(k).strip()}
        headers_lower = {k.lower(): v for k, v in headers.items()}
        if "user-agent" not in headers_lower:
            headers["User-Agent"] = "echo-mcp-broker/6.26 linux/amd64"

        if transport_type == "streamable_http":
            http_client = httpx.AsyncClient(
                headers=headers,
                timeout=httpx.Timeout(15.0, read=300.0)
            )
            await stack.enter_async_context(http_client)
            mcp_transport = await stack.enter_async_context(streamable_http_client(url, http_client=http_client))
            read_stream = mcp_transport[0]
            write_stream = mcp_transport[1]
        else:
            mcp_transport = await stack.enter_async_context(sse_client(url, headers=headers, timeout=15.0))
            read_stream = mcp_transport[0]
            write_stream = mcp_transport[1]
    else:
        raise ValueError(f"Type MCP non supporté : {category}")

    return read_stream, write_stream


async def _acquire_session_holder(
    user_id: str,
    service: str,
    credentials_str: str,
    account_id: Optional[str] = None,
) -> tuple[_SessionHolder, str]:
    """Récupère le _SessionHolder actif ou en initialise un nouveau."""
    from server import SERVICE_SCHEMAS

    cache_key, cred_hash = _build_cache_key(
        user_id, service, credentials_str, account_id=account_id
    )
    category = (SERVICE_SCHEMAS.get(service) or {}).get("category")
    idle_ttl = (
        MCP_EPHEMERAL_IDLE_TTL_SEC if category == "mcp_ephemeral" else None
    )

    async with _get_session_lock(cache_key):
        holder = _SESSIONS.get(cache_key)
        if holder is not None:
            if holder.cred_hash == cred_hash and holder.session is not None:
                holder.touch()
                return holder, cache_key

            # Identifiants modifiés ou session morte : fermeture par sa tâche propriétaire
            _remove_holder_from_cache(cache_key, expected_holder=holder)
            await holder.close()

        holder = _SessionHolder(
            lambda stack: _open_transport(
                stack, user_id, service, credentials_str, cache_key=cache_key
            ),
            cred_hash,
            cache_key=cache_key,
            idle_ttl=idle_ttl,
        )
        await holder.start()
        _SESSIONS[cache_key] = holder
        return holder, cache_key


async def _get_or_create_session(
    user_id: str,
    service: str,
    credentials_str: str,
    account_id: Optional[str] = None,
) -> tuple[ClientSession, str]:
    """Récupère une session MCP existante ou en initialise une nouvelle."""
    holder, cache_key = await _acquire_session_holder(
        user_id, service, credentials_str, account_id=account_id
    )
    return holder.session, cache_key


async def _execute_session_rpc(
    holder: _SessionHolder, coro_factory, op_label: str, service: str
):
    """Exécute un appel RPC MCP protégé par le suivi et le timeout."""
    holder.begin_call()
    try:
        return await asyncio.wait_for(
            coro_factory(), timeout=MCP_TOOL_CALL_TIMEOUT
        )
    except asyncio.TimeoutError as te:
        raise TimeoutError(
            f"Délai dépassé ({MCP_TOOL_CALL_TIMEOUT}s) lors {op_label} "
            f"sur '{service}'. La session MCP est réinitialisée."
        ) from te
    finally:
        holder.end_call()


async def proxy_mcp_request(payload: dict) -> dict:
    """
    Exécute une requête JSON-RPC sur le bon client MCP (Stdio ou SSE).
    Attend un payload de la forme Data-Driven (Universal MCP Tool) :
    {
        "user_id": "...",
        "service": "google_workspace",
        "rpc_request": {"jsonrpc": "2.0", "method": "tools/list", "id": 1, "params": {}}
    }
    """
    user_id = payload.get("user_id")
    chat_id = payload.get("chat_id")
    service = payload.get("service")
    account_id = payload.get("account_id")
    credentials = payload.get("credentials", "")
    rpc_request = payload.get("rpc_request", {})

    if not user_id:
        user_id = user_id_var.get()
    if not chat_id:
        chat_id = chat_id_var.get()
    if chat_id:
        chat_id_var.set(chat_id)

    method = rpc_request.get("method")
    params = rpc_request.get("params", {})

    if not service or not method:
        raise ValueError("Paramètres 'service' ou 'rpc_request.method' manquants.")

    declared_tickets = [str(t) for t in (payload.get("stage_tickets") or []) if t]
    all_tickets: set[str] = set(declared_tickets)

    try:
        schema_def, credentials_dict = _parse_and_validate_credentials(service, credentials)
        cache_key_preview, _ = _build_cache_key(user_id, service, credentials, account_id=account_id)
        provider = get_service_provider(service)
        await provider.sync_credentials(user_id, credentials_dict)

        if method == "tools/call":
            name = params.get("name")
            args = dict(params.get("arguments") or {})
            allow_local_path = schema_def.get("category") in ("mcp_resident", "mcp_ephemeral")
            args, consumed_tickets = resolve_stage_tickets_in_args(
                user_id, args, allow_local_path=allow_local_path
            )
            all_tickets.update(consumed_tickets)
            args, short_circuit = await provider.before_tool_call(
                user_id,
                name,
                args,
                chat_id=chat_id,
                credentials=credentials_dict,
                account_id=account_id,
            )
            if short_circuit is not None:
                return short_circuit
        elif method != "tools/list":
            raise ValueError(f"Méthode non supportée par le proxy : {method}")

        holder, cache_key = await _acquire_session_holder(
            user_id, service, credentials, account_id=account_id
        )
        session = holder.session

        try:
            if method == "tools/list":
                tools_res = await _execute_session_rpc(
                    holder,
                    lambda: session.list_tools(),
                    "de tools/list",
                    service,
                )
                dumped_tools = _dump(tools_res)
                return await provider.after_list_tools(
                    user_id, dumped_tools, credentials=credentials_dict
                )

            call_res = await _execute_session_rpc(
                holder,
                lambda: session.call_tool(name, args),
                f"de l'appel '{name}'",
                service,
            )
            dumped = _dump(call_res)
            return await provider.after_tool_call(
                user_id,
                name,
                dumped,
                chat_id=chat_id,
                credentials=credentials_dict,
                cache_key=cache_key or cache_key_preview,
            )
        except BaseException:
            await _evict_session(cache_key, expected_holder=holder)
            raise
    finally:
        for ticket_id in all_tickets:
            try:
                cleanup_stage_ticket(user_id, ticket_id)
            except Exception as cleanup_exc:
                logger.warning("Échec purge ticket staging '%s' : %s", ticket_id, cleanup_exc)
