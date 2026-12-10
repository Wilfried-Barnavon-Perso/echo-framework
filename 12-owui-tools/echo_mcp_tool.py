# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Universal MCP Tool
author: ECHO
version: 6.43.4.1
description: Outil universel d'interrogation et d'exécution sur l'infrastructure MCP via routage dynamique.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.43.4.1: Support universel echo-file://, echo-file-b64:// et echo-file-text:// dans call_mcp_function via POST /stage_file.  # noqa: E501
# 6.43.3.1: Propagation de setup_guide dans _build_error_dict vers tool_advisor.
# 6.37.0.1: Internationalisation echo_i18n des statuts list_mcp_functions, call_mcp_function et upload_file_to_drive.
# 6.31.0.1: Généralisation wrap_tool_output (-> dict) et _wrap_mcp_error avec error_code sur les 3 outils MCP.
# 6.26.8.1: En-tête Accept StreamableHTTP + déballage JSON-RPC 2.0 sur /mcp et désactivation du fallback compte unique sur stdio_mcp/remote_mcp hors 'default'.  # noqa: E501
import os
import sys
import json
import base64
import asyncio
import mimetypes
import httpx
from typing import Any, AsyncIterator, Literal, Optional
from pydantic import BaseModel

sys.path.append("/app/backend/echo_libs")
from echo_constants import (  # noqa: E402
    MCP_FILE_REF_PREFIX_B64,
    MCP_FILE_REF_PREFIX_PATH,
    MCP_FILE_REF_PREFIX_TEXT,
    MCP_INLINE_MAX_FILE_BYTES,
    MCP_STAGE_CHUNK_BYTES,
    MCP_STAGE_MAX_FILE_BYTES,
    MCP_STAGE_TICKET_PREFIX,
)
from echo_core import echo_tool, wrap_tool_output  # noqa: E402
from echo_events import EchoEvents  # noqa: E402
import echo_i18n  # noqa: E402
from echo_paths import extract_clean_filename, resolve_user_exportable_file_path  # noqa: E402

FALLBACK_NATIVE_TOOLS: dict[str, list[str]] = {
    "corporate": ["search_french_company", "check_bodacc_announcements"],
    "jobs_omnisearch": ["search_jobs", "get_job_details"],
    "academic": ["search_academic_papers", "get_macro_indicators"],
}


class Tools:
    class Valves(BaseModel):
        pass

    def __init__(self):
        self.valves = self.Valves()
        self.schemas_url = "http://echo-mcp-broker:8000/schemas"
        self.mcp_native_url = "http://echo-mcp-broker:8000/mcp"
        self.proxy_url = "http://echo-mcp-broker:8000/proxy_mcp"
        self.upload_drive_url = "http://echo-mcp-broker:8000/upload_drive"
        self.stage_file_url = "http://echo-mcp-broker:8000/stage_file"

    async def _get_service_schema(self, service: str) -> dict:
        """Récupère dynamiquement le schéma de routage d'un serveur MCP."""
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(self.schemas_url, timeout=2.0)
                schemas = resp.json()
                if isinstance(schemas, dict):
                    entry = schemas.get(service)
                    if isinstance(entry, dict) and entry:
                        return entry
        except Exception:
            pass
        if service in FALLBACK_NATIVE_TOOLS:
            return {
                "category": "mcp_native",
                "native_tools": list(FALLBACK_NATIVE_TOOLS[service]),
            }
        return {}

    async def _get_category(self, service: str) -> str:
        """Récupère dynamiquement la taxonomie d'un serveur pour déterminer son routage."""
        schema = await self._get_service_schema(service)
        return str(schema.get("category") or "uncategorized")

    def _fetch_credentials(
        self,
        user_id: str,
        service: str,
        account_id: Optional[str] = None,
    ) -> tuple[str, Optional[dict]]:
        """Extrait les credentials de l'Identity Vault pour l'utilisateur et le compte spécifiés."""
        try:
            from echo_state_manager import EchoStateManager
            state = EchoStateManager(user_id=user_id)
            if not account_id or not str(account_id).strip():
                rows = state.list_vault_credentials(service)
                if not rows:
                    return "", None
                if len(rows) == 1:
                    return rows[0][1], None
                accounts_summary = []
                for acc, raw_creds in rows:
                    desc = ""
                    try:
                        parsed = json.loads(raw_creds)
                        if isinstance(parsed, dict) and parsed.get("description"):
                            desc = str(parsed["description"]).strip()
                    except Exception:
                        desc = ""
                    accounts_summary.append(f"{acc} ({desc})" if desc else str(acc))
                msg = (
                    f"Plusieurs entrées existent pour '{service}' "
                    f"({', '.join(accounts_summary)}). Spécifiez explicitement 'account_id'."
                )
                return "", {
                    "status": "error",
                    "error": msg,
                    "message": msg,
                    "service": service,
                    "available_accounts": [acc for acc, _ in rows],
                }

            allow_fallback = (
                service not in ("stdio_mcp", "remote_mcp")
                or str(account_id).strip() == "default"
            )
            creds = state.get_vault_credential(
                service, account_id, allow_single_fallback=allow_fallback
            )
            if creds:
                return creds, None
            available = [acc for acc, _ in state.list_vault_credentials(service)]
            if available:
                msg = (
                    f"Compte '{account_id}' introuvable pour '{service}' "
                    f"(comptes disponibles : {', '.join(available)})."
                )
                return "", {
                    "status": "error",
                    "error": msg,
                    "message": msg,
                    "service": service,
                    "available_accounts": available,
                }
            return "", None
        except Exception:
            return "", None

    @staticmethod
    def _format_transport_error(service: str, action_label: str, exc: Exception) -> dict:
        if isinstance(exc, httpx.TimeoutException):
            msg = f"{type(exc).__name__}: délai dépassé lors de l'appel à '{service}' ({action_label})."
            return {
                "status": "error",
                "error": msg,
                "message": msg,
            }
        err_msg = str(exc).strip() or type(exc).__name__
        return {"status": "error", "error": err_msg, "message": err_msg}

    @staticmethod
    def _compact_mcp_payload(data: Any, unwrap_result: bool = True) -> Any:
        if (
            isinstance(data, dict)
            and "structuredContent" in data
            and data["structuredContent"] is not None
        ):
            content = data.get("content")
            has_non_text = isinstance(content, list) and any(
                isinstance(c, dict) and c.get("type") != "text" for c in content
            )
            if not has_non_text:
                sc = data["structuredContent"]
                if unwrap_result and not data.get("isError"):
                    if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
                        return sc["result"]
                    if set(data.keys()) <= {
                        "content",
                        "structuredContent",
                        "isError",
                        "_meta",
                        "resultType",
                    }:
                        return sc
                compacted = dict(data)
                compacted.pop("content", None)
                compacted.pop("_meta", None)
                compacted.pop("resultType", None)
                return compacted
        return data

    @staticmethod
    def _format_tools_catalog(
        data: Any,
        query: Optional[str] = None,
        allowed_tool_names: Optional[list[str]] = None,
    ) -> str:
        if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
            return json.dumps(data, ensure_ascii=False)
        raw_tools = data["tools"]
        if allowed_tool_names:
            allowed_set = set(allowed_tool_names)
            raw_tools = [
                t for t in raw_tools
                if isinstance(t, dict) and t.get("name") in allowed_set
            ]
        q_tokens = [t for t in str(query or "").casefold().split() if t]
        formatted_lines = []
        for tool in raw_tools:
            if not isinstance(tool, dict):
                continue
            t_name = str(tool.get("name") or "")
            t_desc = str(tool.get("description") or "")
            if q_tokens:
                haystack = f"{t_name} {t_desc}".casefold()
                if not all(tok in haystack for tok in q_tokens):
                    continue
            compact_tool: dict[str, Any] = {"name": t_name}
            if t_desc:
                compact_tool["description"] = t_desc
            schema = tool.get("inputSchema")
            if isinstance(schema, dict):
                clean_schema: dict[str, Any] = {}
                if "type" in schema:
                    clean_schema["type"] = schema["type"]
                props = schema.get("properties")
                if isinstance(props, dict):
                    clean_props = {}
                    for prop_name, prop_def in props.items():
                        if isinstance(prop_def, dict):
                            clean_props[prop_name] = {
                                k: v for k, v in prop_def.items() if k != "title"
                            }
                        else:
                            clean_props[prop_name] = prop_def
                    clean_schema["properties"] = clean_props
                if "required" in schema:
                    clean_schema["required"] = schema["required"]
                compact_tool["inputSchema"] = clean_schema
            formatted_lines.append(
                json.dumps(compact_tool, ensure_ascii=False, separators=(",", ":"))
            )
        inner = ",\n".join(formatted_lines)
        tools_block = f"[\n{inner}\n]" if inner else "[]"
        return f'{{"service_tools_count":{len(raw_tools)},"tools":{tools_block}}}'

    @staticmethod
    def _build_error_dict(service: str, action_label: str, data: Any) -> dict:
        msg = f"Erreur lors de l'appel '{action_label}' sur '{service}'."
        if isinstance(data, dict):
            sc = data.get("structuredContent")
            if isinstance(sc, dict) and (sc.get("message") or sc.get("error")):
                msg = str(sc.get("message") or sc.get("error"))
            elif data.get("message") or data.get("error"):
                raw_err = data.get("message") or data.get("error")
                msg = json.dumps(raw_err, ensure_ascii=False) if isinstance(raw_err, dict) else str(raw_err)
            elif isinstance(data.get("content"), list):
                for item in data["content"]:
                    if isinstance(item, dict) and item.get("text"):
                        txt = str(item["text"]).strip()
                        try:
                            parsed = json.loads(txt)
                            if isinstance(parsed, dict) and (parsed.get("message") or parsed.get("error")):
                                msg = str(parsed.get("message") or parsed.get("error"))
                            else:
                                msg = txt[:500]
                        except Exception:
                            msg = txt[:500]
                        break
        err_out = {
            "status": "error",
            "error": msg,
            "message": msg,
            "service": service,
            "action": action_label,
            "details": Tools._compact_mcp_payload(data, unwrap_result=False),
        }
        if isinstance(data, dict) and data.get("user_required_instructions"):
            err_out["user_required_instructions"] = data["user_required_instructions"]
        if isinstance(data, dict) and data.get("setup_guide"):
            err_out["setup_guide"] = data["setup_guide"]
        return err_out

    @staticmethod
    def _wrap_mcp_error(err_dict: dict, default_code: str = "mcp_error") -> dict:
        msg = str(err_dict.get("message") or err_dict.get("error") or "Erreur MCP.")
        status_meta = {k: v for k, v in err_dict.items() if k not in ("error", "message")}
        status_meta["status"] = "error"
        status_meta.setdefault("error_code", default_code)
        return wrap_tool_output(text=f"❌ {msg}", status=status_meta)

    async def _cleanup_staged_tickets(self, user_id: str, tickets: list[str]) -> None:
        if not tickets:
            return
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
            for ticket_id in tickets:
                if not ticket_id:
                    continue
                try:
                    await client.delete(
                        f"{self.stage_file_url}/{ticket_id}",
                        headers={"x-openwebui-user-id": str(user_id)},
                    )
                except Exception:
                    pass

    async def _prepare_staged_arguments(
        self,
        user_id: str,
        chat_id: str,
        arguments: dict,
        category: Optional[str],
    ) -> tuple[dict, list[str], Optional[dict]]:
        def _parse_file_ref(val: str) -> Optional[tuple[str, str]]:
            if val.startswith(MCP_FILE_REF_PREFIX_PATH):
                return "path", val[len(MCP_FILE_REF_PREFIX_PATH):]
            if val.startswith(MCP_FILE_REF_PREFIX_B64):
                return "b64", val[len(MCP_FILE_REF_PREFIX_B64):]
            if val.startswith(MCP_FILE_REF_PREFIX_TEXT):
                return "text", val[len(MCP_FILE_REF_PREFIX_TEXT):]
            return None

        refs: list[tuple[str, str]] = []
        seen_refs: set[tuple[str, str]] = set()

        def _collect_file_refs(node: Any) -> None:
            if isinstance(node, dict):
                for v in node.values():
                    _collect_file_refs(v)
            elif isinstance(node, list):
                for item in node:
                    _collect_file_refs(item)
            elif isinstance(node, str):
                parsed = _parse_file_ref(node)
                if parsed is not None and parsed not in seen_refs:
                    seen_refs.add(parsed)
                    refs.append(parsed)

        _collect_file_refs(arguments)
        if not refs:
            return arguments, [], None

        if category == "mcp_native":
            msg = "Le staging de fichiers (echo-file://) n'est pas supporté pour les serveurs MCP natifs."
            return arguments, [], {
                "status": "error",
                "error_code": "file_staging_unsupported",
                "error": msg,
                "message": msg,
            }

        ref_map: dict[tuple[str, str], str] = {}
        created_tickets: list[str] = []

        async def _fail(code: str, msg: str) -> tuple[dict, list[str], dict]:
            await self._cleanup_staged_tickets(user_id, created_tickets)
            return arguments, [], {
                "status": "error",
                "error_code": code,
                "error": msg,
                "message": msg,
            }

        async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0)) as client:
            for mode, raw_ref in refs:
                if mode == "path" and category == "mcp_remote":
                    return await _fail(
                        "file_staging_unsupported_for_remote",
                        "Le passage par chemin local (echo-file://) n'est pas supporté pour un serveur MCP distant. "
                        "Utiliser echo-file-b64:// ou echo-file-text://.",
                    )

                local_path = resolve_user_exportable_file_path(
                    user_id=user_id, chat_id=chat_id, target=raw_ref
                )
                if not local_path:
                    return await _fail(
                        "file_not_found",
                        f"Fichier introuvable ou inaccessible pour la référence : {raw_ref}",
                    )

                try:
                    total_size = os.path.getsize(local_path)
                except OSError as size_err:
                    return await _fail("file_not_found", f"Impossible de lire la taille du fichier : {size_err}")

                if mode in ("b64", "text") and total_size > MCP_INLINE_MAX_FILE_BYTES:
                    return await _fail(
                        "file_too_large_inline",
                        f"Fichier trop volumineux pour {mode} ({total_size} > {MCP_INLINE_MAX_FILE_BYTES} octets).",
                    )
                if mode == "path" and total_size > MCP_STAGE_MAX_FILE_BYTES:
                    return await _fail(
                        "file_too_large",
                        f"Fichier trop volumineux pour le staging ({total_size} > {MCP_STAGE_MAX_FILE_BYTES} octets).",
                    )

                clean_name = extract_clean_filename(local_path) or os.path.basename(local_path)
                meta_b64 = base64.b64encode(
                    json.dumps(
                        {"user_id": user_id, "filename": clean_name, "total_size": total_size},
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).decode("ascii")

                try:
                    resp = await client.post(
                        self.stage_file_url,
                        headers={
                            "x-openwebui-user-id": str(user_id),
                            "x-echo-stage-meta": meta_b64,
                            "Content-Type": "application/octet-stream",
                            "Content-Length": str(total_size),
                        },
                        content=self._iter_local_file_chunks(local_path),
                        timeout=httpx.Timeout(600.0, connect=10.0),
                    )
                    try:
                        data = resp.json()
                    except Exception:
                        data = {"message": resp.text or f"HTTP {resp.status_code}"}
                    ticket = str(data.get("ticket") or "").strip() if isinstance(data, dict) else ""
                    if resp.status_code >= 400 or not ticket:
                        err_msg = (
                            str(data.get("message") or data.get("error") or f"HTTP {resp.status_code}")
                            if isinstance(data, dict)
                            else f"HTTP {resp.status_code}"
                        )
                        return await _fail("file_staging_error", err_msg)
                except Exception as exc:
                    return await _fail("file_staging_error", str(exc))

                created_tickets.append(ticket)
                ref_map[(mode, raw_ref)] = f"{MCP_STAGE_TICKET_PREFIX}{mode}:{ticket}"

        def _rewrite_node(node: Any) -> Any:
            if isinstance(node, dict):
                return {k: _rewrite_node(v) for k, v in node.items()}
            if isinstance(node, list):
                return [_rewrite_node(item) for item in node]
            if isinstance(node, str):
                parsed = _parse_file_ref(node)
                if parsed is not None:
                    return ref_map[parsed]
            return node

        return _rewrite_node(arguments), created_tickets, None

    async def _execute_broker_rpc(
        self,
        service: str,
        user_id: str,
        chat_id: str,
        account_id: Optional[str],
        credentials: str,
        rpc: dict,
        timeout_sec: float,
        category: Optional[str] = None,
        stage_tickets: Optional[list[str]] = None,
    ) -> tuple[dict, str]:
        if category is None:
            category = await self._get_category(service)
        timeout = httpx.Timeout(timeout_sec, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            if category == "mcp_native":
                b64_creds = (
                    base64.b64encode(credentials.encode("utf-8")).decode("ascii")
                    if credentials
                    else ""
                )
                headers = {
                    "Accept": "application/json, text/event-stream",
                    "x-openwebui-user-id": str(user_id),
                    "x-openwebui-chat-id": chat_id,
                    "x-echo-credentials": b64_creds,
                }
                resp = await client.post(self.mcp_native_url, json=rpc, headers=headers)
                data: Any = None
                try:
                    data = resp.json()
                except Exception:
                    content_type = (resp.headers.get("content-type") or "").lower()
                    if "text/event-stream" in content_type or "data:" in resp.text:
                        for line in resp.text.splitlines():
                            stripped_line = line.strip()
                            if stripped_line.startswith("data:"):
                                payload_str = stripped_line[5:].strip()
                                if payload_str:
                                    try:
                                        data = json.loads(payload_str)
                                        break
                                    except Exception:
                                        pass
                    if data is None:
                        data = {
                            "status": "error",
                            "message": resp.text or f"HTTP {resp.status_code}",
                        }
                if isinstance(data, dict) and data.get("jsonrpc") == "2.0":
                    if data.get("error") is not None:
                        err_obj = data["error"]
                        err_msg = (
                            err_obj.get("message")
                            if isinstance(err_obj, dict)
                            else str(err_obj)
                        )
                        data = {
                            "status": "error",
                            "error": err_msg,
                            "message": err_msg,
                            "jsonrpc_error": err_obj,
                        }
                    elif isinstance(data.get("result"), dict):
                        data = data["result"]
                is_err = (
                    resp.status_code >= 400
                    or (isinstance(data, dict) and (
                        data.get("status") == "error"
                        or data.get("isError") is True
                        or "error" in data
                    ))
                )
                status_val = "error" if is_err else "success"
            else:
                payload = {
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "service": service,
                    "account_id": account_id,
                    "credentials": credentials,
                    "rpc_request": rpc,
                }
                if stage_tickets:
                    payload["stage_tickets"] = list(stage_tickets)
                resp = await client.post(self.proxy_url, json=payload)
                try:
                    data = resp.json()
                except Exception:
                    data = {"status": "error", "message": resp.text or f"HTTP {resp.status_code}"}
                is_err = (
                    resp.status_code >= 400
                    or (isinstance(data, dict) and (
                        data.get("status") == "error"
                        or data.get("isError") is True
                        or (
                            isinstance(data.get("structuredContent"), dict)
                            and data["structuredContent"].get("status") == "error"
                        )
                    ))
                )
                status_val = "error" if is_err else "success"
        return data, status_val

    @echo_tool
    async def list_mcp_functions(
        self,
        service: str,
        account_id: Optional[str] = None,
        query: Optional[str] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None
    ) -> dict:
        """Découvre les fonctions et schémas d'arguments exposés par un serveur MCP."""
        if not __user__:
            return wrap_tool_output(
                text="❌ Erreur: Contexte manquant.",
                status={"status": "error", "error_code": "missing_context", "service": service, "action": "tools/list"},
            )

        events = EchoEvents(__event_emitter__, __event_call__)
        lang = echo_i18n.resolve_backend_lang(
            user_id=__user__.get("id"),
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        await events.status(
            echo_i18n.t(
                "echo.tool.mcp.routing_query", lang, service=service
            )
        )

        chat_id = str((__metadata__ or {}).get("chat_id") or "")
        credentials, cred_err = self._fetch_credentials(__user__["id"], service, account_id)
        if cred_err is not None:
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.access_warning",
                    lang,
                    service=service,
                    message=cred_err["message"][:120],
                ),
                done=True,
            )
            return self._wrap_mcp_error(cred_err, default_code="credentials_error")
        rpc = {"jsonrpc": "2.0", "method": "tools/list", "id": 1}

        schema = await self._get_service_schema(service)
        try:
            data, status_val = await self._execute_broker_rpc(
                service=service,
                user_id=__user__["id"],
                chat_id=chat_id,
                account_id=account_id,
                credentials=credentials,
                rpc=rpc,
                timeout_sec=65.0,
                category=schema.get("category"),
            )
            if status_val == "error":
                err_dict = self._build_error_dict(service, "tools/list", data)
                await events.status(
                    echo_i18n.t(
                        "echo.tool.mcp.access_warning",
                        lang,
                        service=service,
                        message=err_dict["message"][:120],
                    ),
                    done=True,
                )
                return self._wrap_mcp_error(err_dict, default_code="mcp_rpc_error")
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.schemas_fetched", lang, service=service
                ),
                done=True,
            )
            catalog_text = self._format_tools_catalog(
                data,
                query=query,
                allowed_tool_names=schema.get("native_tools"),
            )
            return wrap_tool_output(
                text=catalog_text,
                status={"status": "success", "service": service, "action": "tools/list"},
            )
        except Exception as e:
            err = self._format_transport_error(service, "tools/list", e)
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.service_error",
                    lang,
                    service=service,
                    message=err["message"],
                ),
                done=True,
            )
            return self._wrap_mcp_error(err, default_code="transport_error")

    @echo_tool
    async def call_mcp_function(
        self,
        service: str,
        function_name: str,
        arguments: dict = None,
        account_id: Optional[str] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None
    ) -> dict:
        """Exécute une fonction spécifique sur un serveur MCP via le Broker."""
        if not __user__:
            return wrap_tool_output(
                text="❌ Erreur: Contexte manquant.",
                status={
                    "status": "error",
                    "error_code": "missing_context",
                    "service": service,
                    "action": function_name,
                },
            )

        events = EchoEvents(__event_emitter__, __event_call__)
        lang = echo_i18n.resolve_backend_lang(
            user_id=__user__.get("id"),
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        await events.status(
            echo_i18n.t(
                "echo.tool.mcp.executing_function",
                lang,
                function_name=function_name,
                service=service,
            )
        )

        arguments = arguments or {}
        chat_id = str((__metadata__ or {}).get("chat_id") or "")
        credentials, cred_err = self._fetch_credentials(__user__["id"], service, account_id)
        if cred_err is not None:
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.access_warning",
                    lang,
                    service=service,
                    message=cred_err["message"][:120],
                ),
                done=True,
            )
            return self._wrap_mcp_error(cred_err, default_code="credentials_error")
        schema = await self._get_service_schema(service)
        native_tools = schema.get("native_tools")
        if isinstance(native_tools, list) and native_tools and function_name not in native_tools:
            msg = f"Fonction '{function_name}' non exposée par '{service}'."
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.function_not_exposed_status",
                    lang,
                    function_name=function_name,
                    service=service,
                ),
                done=True,
            )
            return wrap_tool_output(
                text=f"❌ {msg}",
                status={
                    "status": "error",
                    "error_code": "function_not_allowed",
                    "service": service,
                    "action": function_name,
                    "allowed_functions": list(native_tools),
                },
            )

        arguments, staged_tickets, stage_err = await self._prepare_staged_arguments(
            __user__["id"], chat_id, arguments, schema.get("category")
        )
        if stage_err is not None:
            await events.status(stage_err["message"][:120], done=True)
            return self._wrap_mcp_error(
                stage_err,
                default_code=stage_err.get("error_code", "file_staging_error"),
            )

        rpc = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": function_name, "arguments": arguments},
            "id": 1,
        }

        try:
            data, status_val = await self._execute_broker_rpc(
                service=service,
                user_id=__user__["id"],
                chat_id=chat_id,
                account_id=account_id,
                credentials=credentials,
                rpc=rpc,
                timeout_sec=90.0,
                category=schema.get("category"),
                stage_tickets=staged_tickets,
            )
            if status_val == "error":
                err_dict = self._build_error_dict(service, function_name, data)
                await events.status(
                    echo_i18n.t(
                        "echo.tool.mcp.function_error_status",
                        lang,
                        service=service,
                        function_name=function_name,
                        message=err_dict["message"][:120],
                    ),
                    done=True,
                )
                return self._wrap_mcp_error(err_dict, default_code="mcp_rpc_error")
            await events.status(
                echo_i18n.t("echo.tool.mcp.execution_done", lang), done=True
            )
            return wrap_tool_output(
                text=json.dumps(self._compact_mcp_payload(data), ensure_ascii=False),
                status={"status": "success", "service": service, "action": function_name},
            )
        except Exception as e:
            if staged_tickets:
                await self._cleanup_staged_tickets(__user__["id"], staged_tickets)
            err = self._format_transport_error(service, function_name, e)
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.service_error",
                    lang,
                    service=service,
                    message=err["message"],
                ),
                done=True,
            )
            return self._wrap_mcp_error(err, default_code="transport_error")

    @staticmethod
    async def _iter_local_file_chunks(
        file_path: str, chunk_size: int = MCP_STAGE_CHUNK_BYTES
    ) -> AsyncIterator[bytes]:
        fh = await asyncio.to_thread(open, file_path, "rb")
        try:
            while True:
                chunk = await asyncio.to_thread(fh.read, chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            await asyncio.to_thread(fh.close)

    @echo_tool
    async def upload_file_to_drive(
        self,
        service: Literal["google_workspace", "microsoft_365"],
        file_ref: str,
        workspace: Optional[Literal["main", "plans", "generated", "sandbox", "files", "browserviews"]] = None,
        remote_folder_id: Optional[str] = None,
        remote_filename: Optional[str] = None,
        overwrite_file_id: Optional[str] = None,
        convert_to_native: bool = False,
        conflict_behavior: Literal["replace", "rename", "fail"] = "replace",
        account_id: Optional[str] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> dict:
        """Envoie en streaming un fichier local ECHO (Codex, /files, browserviews, registre) vers Google Drive ou OneDrive."""
        uid = str((__user__ or {}).get("id") or "").strip()
        if not __user__ or not uid or uid == "anonymous":
            msg = "Erreur: Contexte utilisateur authentifié manquant."
            return wrap_tool_output(
                text=f"❌ {msg}",
                status={
                    "status": "error",
                    "error_code": "missing_context",
                    "service": service,
                    "action": "upload_file_to_drive",
                },
            )

        events = EchoEvents(__event_emitter__, __event_call__)
        lang = echo_i18n.resolve_backend_lang(
            user_id=uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        await events.status(
            echo_i18n.t("echo.tool.mcp.preparing_upload", lang, service=service)
        )
        chat_id = str((__metadata__ or {}).get("chat_id") or "")

        local_path = resolve_user_exportable_file_path(
            user_id=uid,
            chat_id=chat_id,
            target=file_ref,
            workspace=workspace,
        )
        if not local_path:
            msg = f"Fichier local introuvable ou non exportable : '{file_ref}'."
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.local_file_not_found",
                    lang,
                    file_ref=file_ref,
                ),
                done=True,
            )
            return wrap_tool_output(
                text=f"❌ {msg}",
                status={
                    "status": "error",
                    "error_code": "file_not_found",
                    "service": service,
                    "action": "upload_file_to_drive",
                    "file_ref": file_ref,
                },
            )

        total_size = os.path.getsize(local_path)
        target_name = (remote_filename or "").strip() or extract_clean_filename(local_path) or os.path.basename(local_path)
        guessed_mime = mimetypes.guess_type(target_name)[0] or "application/octet-stream"

        credentials, cred_err = self._fetch_credentials(uid, service, account_id)
        if cred_err is not None:
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.access_warning",
                    lang,
                    service=service,
                    message=cred_err["message"][:120],
                ),
                done=True,
            )
            return self._wrap_mcp_error(cred_err, default_code="credentials_error")

        meta_obj = {
            "service": service,
            "user_id": uid,
            "chat_id": chat_id,
            "filename": target_name,
            "total_size": total_size,
            "mime_type": guessed_mime,
            "folder_id": remote_folder_id,
            "overwrite_file_id": overwrite_file_id,
            "convert_to_native": bool(convert_to_native),
            "conflict_behavior": conflict_behavior,
            "account_id": account_id,
        }
        b64_meta = base64.b64encode(json.dumps(meta_obj, ensure_ascii=False).encode("utf-8")).decode("ascii")
        b64_creds = base64.b64encode(credentials.encode("utf-8")).decode("ascii") if credentials else ""

        headers = {
            "x-openwebui-user-id": uid,
            "x-openwebui-chat-id": chat_id,
            "x-echo-upload-meta": b64_meta,
            "Content-Type": "application/octet-stream",
            "Content-Length": str(total_size),
        }
        if b64_creds:
            headers["x-echo-credentials"] = b64_creds

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0)) as client:
                resp = await client.post(
                    self.upload_drive_url,
                    content=self._iter_local_file_chunks(local_path),
                    headers=headers,
                )
            try:
                data = resp.json()
            except Exception:
                data = {"status": "error", "message": resp.text or f"HTTP {resp.status_code}"}

            if resp.status_code >= 400 or (isinstance(data, dict) and data.get("status") == "error"):
                err_dict = self._build_error_dict(service, "upload_file_to_drive", data)
                await events.status(
                    echo_i18n.t(
                        "echo.tool.mcp.upload_error_status",
                        lang,
                        service=service,
                        message=err_dict["message"][:120],
                    ),
                    done=True,
                )
                return self._wrap_mcp_error(err_dict, default_code="upload_error")

            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.upload_success",
                    lang,
                    target_name=target_name,
                    service=service,
                ),
                done=True,
            )
            return wrap_tool_output(
                text=json.dumps(data, ensure_ascii=False),
                status={
                    "status": "success",
                    "service": service,
                    "action": "upload_file_to_drive",
                    "filename": target_name,
                },
            )
        except Exception as e:
            err = self._format_transport_error(service, "upload_file_to_drive", e)
            await events.status(
                echo_i18n.t(
                    "echo.tool.mcp.service_error",
                    lang,
                    service=service,
                    message=err["message"],
                ),
                done=True,
            )
            return self._wrap_mcp_error(err, default_code="transport_error")
