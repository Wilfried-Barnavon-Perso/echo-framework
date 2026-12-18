# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Identity Vault Tool
author: ECHO
version: 6.49.4.1
description: Outil permettant à l'Agent de gérer le Identity Vault (ajout/suppression de serveurs distants ou N8N).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.49.4.1: Déclaration ECHO_TOOL_PACK='vault' et activation à la demande @echo_tool(on_demand=True).
# 6.43.14.1: Bascule de /schemas sur get_internal_http_client() et suppression de l'import local httpx.
# 6.38.1.1: Passage de meta_vars (__metadata__['variables']) dans resolve_backend_lang.
# 6.37.0.1: Internationalisation echo_i18n des confirmations events.confirm.
# 6.31.0.1: Généralisation wrap_tool_output (-> dict) et error_code sur les 3 outils du Coffre.
import sys
import json
from typing import Any, Dict, List, Literal
from pydantic import BaseModel

sys.path.append("/app/backend/echo_libs")
from echo_core import echo_tool, wrap_tool_output  # noqa: E402
from echo_state_manager import (  # noqa: E402
    EchoStateManager,
    KV_SECRET_FIELD_IDS,
    SAFE_PUBLIC_VAULT_FIELD_IDS,
)
from echo_events import EchoEvents  # noqa: E402
from echo_http import get_internal_http_client  # noqa: E402
import echo_i18n  # noqa: E402
from echo_constants import get_headless_block_reason  # noqa: E402


class IdentityServicesCatalogOutput(BaseModel):
    """Schéma de sortie structuré du catalogue des services de l'Identity Vault."""
    categories_services: Dict[str, str]
    services_disponibles_via_mcp_broker: List[Dict[str, Any]]
    services_avec_identites_configurees: List[str]


ECHO_TOOL_PACK = "vault"


class Tools:
    class Valves(BaseModel):
        pass

    def __init__(self):
        self.valves = self.Valves()

    def _init_vault(self, user_id: str) -> EchoStateManager:
        return EchoStateManager(user_id=user_id)

    @echo_tool(on_demand=True)
    async def list_identities_services(
        self,
        category_filter: Literal["all", "mcp_native", "mcp_resident", "mcp_ephemeral", "mcp_remote", "orchestration", "uncategorized"] = "all",
        __user__: dict = None
    ) -> dict:
        """Liste le catalogue des services disponibles et configurés dans l'Identity Vault."""
        if not __user__:
            return wrap_tool_output(
                text="❌ Erreur : Authentification requise.",
                status={"status": "error", "error_code": "missing_context"},
            )

        schemas = {}
        try:
            client = get_internal_http_client()
            resp = await client.get("http://echo-mcp-broker:8000/schemas", timeout=2.0)
            if resp.status_code == 200:
                schemas = resp.json()
        except Exception:
            pass

        schemas.setdefault(
            "n8n_workflows",
            {"category": "orchestration", "name": "Secrets de Workflows n8n"}
        )

        available_services_list = []
        for svc_id, data in schemas.items():
            cat = data.get("category", "uncategorized")
            if category_filter == "all" or cat == category_filter:
                svc_data = {
                    "service": svc_id,
                    "category": cat,
                    "name": data.get("name", svc_id)
                }
                if "user_required_instructions" in data:
                    svc_data["user_required_instructions"] = data["user_required_instructions"]
                available_services_list.append(svc_data)

        if "academic" not in schemas and category_filter in ("all", "mcp_native"):
            available_services_list.append(
                {
                    "service": "academic",
                    "category": "mcp_native",
                    "name": "Academic (arXiv, Semantic Scholar & World Bank)",
                    "auth_required": False,
                }
            )

        state = self._init_vault(__user__["id"])
        services = state.list_vault_services()

        configured_services = []
        for svc in services:
            if category_filter == "all" or schemas.get(svc, {}).get("category", "uncategorized") == category_filter:
                configured_services.append(svc)

        categories_dict = {
            "mcp_native": "Services natifs vers des serveurs MCP distants",
            "mcp_resident": "Services résidents de serveurs MCP préinstallés",
            "mcp_ephemeral": "Services de serveurs MCP installés à la volée (npx/uvx)",
            "mcp_remote": "Services MCP via connexions distantes (HTTP/SSE)",
            "orchestration": "Services d'infrastructure et d'orchestration (SSH, secrets de workflows n8n)",
            "uncategorized": "Autres services et leurs identifiants, non catégorisés"
        }

        catalog_dict = IdentityServicesCatalogOutput(
            categories_services=categories_dict,
            services_disponibles_via_mcp_broker=available_services_list,
            services_avec_identites_configurees=configured_services,
        ).model_dump()
        return wrap_tool_output(
            text=json.dumps(catalog_dict, ensure_ascii=False, indent=2),
            status={"status": "success", "category_filter": category_filter, **catalog_dict},
        )

    @echo_tool(on_demand=True)
    async def list_identities(self, service: str, __user__: dict = None) -> dict:
        """Liste les comptes et identifiants configurés pour un service spécifique de l'Identity Vault."""
        if not __user__:
            return wrap_tool_output(
                text="❌ Erreur : Utilisateur inconnu.",
                status={"status": "error", "error_code": "missing_context"},
            )
        if not service:
            return wrap_tool_output(
                text=(
                    "❌ Erreur : L'argument 'service' est strictement requis. "
                    "Invoquez 'list_identities_services' en cas de doute."
                ),
                status={"status": "error", "error_code": "missing_service"},
            )
        state = self._init_vault(__user__["id"])
        rows = state.list_vault_credentials(service)

        result = []
        for account, creds in rows:
            desc = "Identifiants configurés (masqués)"
            try:
                data = json.loads(creds)
                if isinstance(data, dict) and data.get("description"):
                    desc = str(data["description"])
            except Exception:
                pass
            result.append(f"[Compte: {account} : {desc}]")

        if not result:
            if service == "academic":
                return wrap_tool_output(
                    text=(
                        "[academic] Connecteur Open Data actif nativement sans identifiant requis "
                        "(utilisez directement list_mcp_functions / call_mcp_function)."
                    ),
                    status={"status": "success", "service": service},
                )
            return wrap_tool_output(
                text=f"Aucun compte trouvé pour '{service}'.",
                status={"status": "success", "service": service},
            )
        return wrap_tool_output(
            text=f"[{service}] " + ", ".join(result),
            status={"status": "success", "service": service},
        )

    @echo_tool(on_demand=True)
    async def manage_identity(
        self,
        action: str,
        service: str,
        account_id: str,
        credentials_json: str = "",
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None
    ) -> dict:
        """Ajoute (`add`), met à jour (`update`) ou supprime (`delete`) une identité dans l'Identity Vault après accord utilisateur."""
        if not __user__:
            return wrap_tool_output(
                text="❌ Erreur : Contexte OWUI manquant.",
                status={
                    "status": "error",
                    "error_code": "missing_context",
                    "service": service,
                    "account_id": account_id,
                },
            )
        block_reason = get_headless_block_reason(__metadata__)
        if block_reason:
            return wrap_tool_output(
                text=f"❌ Erreur : {block_reason}",
                status={
                    "status": "error",
                    "error_code": "headless_forbidden",
                    "service": service,
                    "account_id": account_id,
                },
            )

        events = EchoEvents(__event_emitter__, __event_call__)

        def _inline_code(val: Any) -> str:
            text = str(val).replace("\r", " ").replace("\n", " ")
            return f"`` {text} ``" if "`" in text else f"`{text}`"

        if action in ["add", "update"]:
            try:
                payload_dict = json.loads(credentials_json)
                if isinstance(payload_dict, dict):
                    items = []
                    for k, v in payload_dict.items():
                        if k in KV_SECRET_FIELD_IDS:
                            sub_dict = None
                            if isinstance(v, dict):
                                sub_dict = v
                            elif isinstance(v, str) and v.strip():
                                try:
                                    parsed_sub = json.loads(v)
                                    if isinstance(parsed_sub, dict):
                                        sub_dict = parsed_sub
                                except Exception:
                                    sub_dict = None
                            if sub_dict:
                                kv_fmt = ", ".join(
                                    f"{_inline_code(sk)}: `[MASQUÉ]`" for sk in sub_dict
                                )
                            else:
                                kv_fmt = "`[MASQUÉ]`"
                            items.append(f"- *{k}* : {kv_fmt}")
                        elif k in SAFE_PUBLIC_VAULT_FIELD_IDS:
                            items.append(f"- *{k}* : {_inline_code(v)}")
                        else:
                            items.append(f"- *{k}* : `[SECRET MASQUÉ]`")
                    payload_md = "\n".join(items)
                else:
                    payload_md = "`[SECRET BRUT MASQUÉ]`"
            except Exception:
                payload_md = "`[SECRET BRUT MASQUÉ]`"

            lang = echo_i18n.resolve_backend_lang(
                user_id=__user__.get("id"),
                meta_vars=(__metadata__ or {}).get("variables")
                if isinstance(__metadata__, dict)
                else None,
            )
            is_mcp = service in ("remote_mcp", "stdio_mcp")
            if action == "add":
                action_desc = (
                    echo_i18n.t("echo.tool.vault.confirm_add_mcp", lang, account_id=account_id, service=service)
                    if is_mcp
                    else echo_i18n.t("echo.tool.vault.confirm_add_api", lang, account_id=account_id, service=service)
                )
            else:
                action_desc = (
                    echo_i18n.t("echo.tool.vault.confirm_update_mcp", lang, account_id=account_id, service=service)
                    if is_mcp
                    else echo_i18n.t("echo.tool.vault.confirm_update_api", lang, account_id=account_id, service=service)
                )
            details_hdr = echo_i18n.t("echo.tool.vault.config_details_header", lang)
            auth_q = echo_i18n.t("echo.tool.vault.authorize_change_prompt", lang)
            msg_md = f"{action_desc}\n\n{details_hdr}\n{payload_md}\n\n{auth_q}"
            user_consent = await events.confirm(
                echo_i18n.t("echo.tool.vault.system_auth_title", lang),
                msg_md,
            )

            if not user_consent:
                return wrap_tool_output(
                    text="Opération annulée : L'utilisateur a refusé la modification.",
                    status={
                        "status": "cancelled",
                        "error_code": "user_cancelled",
                        "service": service,
                        "account_id": account_id,
                    },
                )

            state = self._init_vault(__user__["id"])
            try:
                state.save_vault_credential(
                    service, account_id, credentials_json, raise_on_error=True
                )
            except Exception as exc:
                return wrap_tool_output(
                    text=f"❌ Erreur lors de la mise à jour du Coffre ({service}/{account_id}) : {exc}",
                    status={
                        "status": "error",
                        "error_code": "vault_error",
                        "action": action,
                        "service": service,
                        "account_id": account_id,
                    },
                )
            return wrap_tool_output(
                text=f"Succès: Source '{account_id}' ({service}) configurée avec succès.",
                status={
                    "status": "success",
                    "action": action,
                    "service": service,
                    "account_id": account_id,
                },
            )

        elif action == "delete":
            lang = echo_i18n.resolve_backend_lang(
                user_id=__user__.get("id"),
                meta_vars=(__metadata__ or {}).get("variables")
                if isinstance(__metadata__, dict)
                else None,
            )
            action_desc = (
                echo_i18n.t("echo.tool.vault.confirm_delete_mcp", lang, account_id=account_id, service=service)
                if service in ("remote_mcp", "stdio_mcp")
                else echo_i18n.t("echo.tool.vault.confirm_delete_api", lang, account_id=account_id, service=service)
            )
            irreversible_q = echo_i18n.t(
                "echo.tool.vault.irreversible_delete_prompt", lang
            )
            msg_md = f"{action_desc}\n\n{irreversible_q}"
            user_consent = await events.confirm(
                echo_i18n.t("echo.tool.vault.destructive_action_title", lang),
                msg_md,
            )

            if not user_consent:
                return wrap_tool_output(
                    text="Opération annulée : L'utilisateur a refusé la suppression.",
                    status={
                        "status": "cancelled",
                        "error_code": "user_cancelled",
                        "service": service,
                        "account_id": account_id,
                    },
                )

            state = self._init_vault(__user__["id"])
            try:
                state.delete_vault_credential(service, account_id, raise_on_error=True)
            except Exception as exc:
                return wrap_tool_output(
                    text=f"❌ Erreur lors de la mise à jour du Coffre ({service}/{account_id}) : {exc}",
                    status={
                        "status": "error",
                        "error_code": "vault_error",
                        "action": action,
                        "service": service,
                        "account_id": account_id,
                    },
                )
            return wrap_tool_output(
                text=f"Succès: Source '{account_id}' supprimée.",
                status={
                    "status": "success",
                    "action": action,
                    "service": service,
                    "account_id": account_id,
                },
            )

        return wrap_tool_output(
            text="❌ Erreur : action invalide (utiliser add, update, ou delete).",
            status={
                "status": "error",
                "error_code": "invalid_action",
                "action": action,
                "service": service,
                "account_id": account_id,
            },
        )
