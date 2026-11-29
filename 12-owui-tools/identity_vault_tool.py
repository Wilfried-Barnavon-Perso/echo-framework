# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Identity Vault Tool
author: ECHO
version: 6.26.7.1
description: Outil permettant à l'Agent de gérer le Identity Vault (ajout/suppression de serveurs distants ou N8N).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.26.7.1: Annonce academic Open Data dans catalogue, message list_identities(academic) et masquage KV_SECRET_FIELD_IDS.  # noqa: E501
# 6.26.5.1: Masquage SAFE_PUBLIC_VAULT_FIELD_IDS, remote_mcp/stdio_mcp, libellés n8n_workflows et raise_on_error=True.
# 6.20.3.1: Migration des confirmations manage_identity (add/update/delete) vers events.confirm (Markdown).
# 6.10.0.1: Mutualisation du blocage headless/automatisation via get_headless_block_reason dans manage_identity.
# 5.233.0.1: Généralisation de l'encapsulation @echo_tool sur les 3 outils et typage du schéma de sortie IdentityServicesCatalogOutput.
import sys
import json
from typing import Any, Dict, List, Literal, Union
from pydantic import BaseModel

sys.path.append("/app/backend/echo_libs")
from echo_core import echo_tool  # noqa: E402
from echo_state_manager import (  # noqa: E402
    EchoStateManager,
    KV_SECRET_FIELD_IDS,
    SAFE_PUBLIC_VAULT_FIELD_IDS,
)
from echo_events import EchoEvents  # noqa: E402
from echo_constants import get_headless_block_reason  # noqa: E402


class IdentityServicesCatalogOutput(BaseModel):
    """Schéma de sortie structuré du catalogue des services de l'Identity Vault."""
    categories_services: Dict[str, str]
    services_disponibles_via_mcp_broker: List[Dict[str, Any]]
    services_avec_identites_configurees: List[str]


class Tools:
    class Valves(BaseModel):
        pass

    def __init__(self):
        self.valves = self.Valves()

    def _init_vault(self, user_id: str) -> EchoStateManager:
        return EchoStateManager(user_id=user_id)

    @echo_tool
    async def list_identities_services(
        self,
        category_filter: Literal["all", "mcp_native", "mcp_resident", "mcp_ephemeral", "mcp_remote", "orchestration", "uncategorized"] = "all",
        __user__: dict = None
    ) -> Union[IdentityServicesCatalogOutput, str]:
        """Liste le catalogue des services disponibles et configurés dans l'Identity Vault."""
        if not __user__:
            return "Erreur: Auth requise."

        import httpx
        schemas = {}
        try:
            async with httpx.AsyncClient() as client:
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

        return IdentityServicesCatalogOutput(
            categories_services=categories_dict,
            services_disponibles_via_mcp_broker=available_services_list,
            services_avec_identites_configurees=configured_services
        )

    @echo_tool
    async def list_identities(self, service: str, __user__: dict = None) -> str:
        """Liste les comptes et identifiants configurés pour un service spécifique de l'Identity Vault."""
        if not __user__:
            return "Erreur: Utilisateur inconnu."
        if not service:
            return "Erreur: L'argument 'service' est strictement requis. Invoquez 'list_identities_services' en cas de doute."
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
                return (
                    "[academic] Connecteur Open Data actif nativement sans identifiant requis "
                    "(utilisez directement list_mcp_functions / call_mcp_function)."
                )
            return f"Aucun compte trouvé pour '{service}'."
        return f"[{service}] " + ", ".join(result)

    @echo_tool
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
    ) -> str:
        """Ajoute (`add`), met à jour (`update`) ou supprime (`delete`) une identité dans l'Identity Vault après accord utilisateur."""
        if not __user__:
            return "Erreur: Contexte OWUI manquant."
        block_reason = get_headless_block_reason(__metadata__)
        if block_reason:
            return f"Erreur : {block_reason}"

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

            action_fr = "ajouter" if action == "add" else "mettre à jour"

            if service in ("remote_mcp", "stdio_mcp"):
                action_desc = (
                    f"L'Agent souhaite **{action_fr}** le Serveur MCP distant "
                    f"nommé **{account_id}** (`{service}`) :"
                )
            else:
                action_desc = (
                    f"L'Agent souhaite **{action_fr}** les identifiants d'API "
                    f"pour **{account_id}** (`{service}`) :"
                )

            msg_md = (
                f"{action_desc}\n\n"
                f"**Détails de la configuration :**\n{payload_md}\n\n"
                f"Autoriser cette modification sur votre environnement ?"
            )
            user_consent = await events.confirm("Demande d'autorisation système", msg_md)

            if not user_consent:
                return "Opération annulée : L'utilisateur a refusé la modification."

            state = self._init_vault(__user__["id"])
            try:
                state.save_vault_credential(
                    service, account_id, credentials_json, raise_on_error=True
                )
            except Exception as exc:
                return f"Erreur lors de la mise à jour du Coffre ({service}/{account_id}) : {exc}"
            return f"Succès: Source '{account_id}' ({service}) configurée avec succès."

        elif action == "delete":
            if service in ("remote_mcp", "stdio_mcp"):
                action_desc = (
                    f"L'Agent demande la **suppression définitive** du Serveur MCP distant "
                    f"nommé **{account_id}** (`{service}`)."
                )
            else:
                action_desc = (
                    f"L'Agent demande la **suppression définitive** des identifiants "
                    f"pour **{account_id}** (`{service}`)."
                )

            msg_md = (
                f"{action_desc}\n\n"
                f"Cette action est irréversible. Confirmer la suppression ?"
            )
            user_consent = await events.confirm("Action Destructive Requise", msg_md)

            if not user_consent:
                return "Opération annulée : L'utilisateur a refusé la suppression."

            state = self._init_vault(__user__["id"])
            try:
                state.delete_vault_credential(service, account_id, raise_on_error=True)
            except Exception as exc:
                return f"Erreur lors de la mise à jour du Coffre ({service}/{account_id}) : {exc}"
            return f"Succès: Source '{account_id}' supprimée."

        return "Erreur: action invalide (utiliser add, update, ou delete)."
