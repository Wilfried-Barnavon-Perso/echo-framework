# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO MCP BROKER
VERSION : 6.54.1.1
AUTEUR : Wilfried BARNAVON & ECHO Team
DATE MAJ : 2026-12-13
===============================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.54.1.1: Middleware EchoTraceASGIMiddleware (traceparent W3C) et logs JSON structurés.
# 6.44.1.1: Ajout du champ optionnel 'shell' (auto/posix/cmd/powershell/raw) dans SERVICE_SCHEMAS['ssh'].  # noqa: E501
# 6.43.4.1: Routes POST /stage_file, DELETE /stage_file/{ticket_id} et reset_stage_root au démarrage.  # noqa: E501
# 6.43.3.1: Retrait user_required_instructions de SERVICE_SCHEMAS et pointeur setup_guide='mcp_connectors_setup' sur AuthRequiredError.  # noqa: E501
# 6.26.12.1: Orientation user_required_instructions (jobs_omnisearch, ssh) vers 'Espace de travail → Coffre & Identité'.  # noqa: E501
import base64
import json
import logging
import os
import sys
from pathlib import Path
import uvicorn
from starlette.requests import Request
from starlette.responses import PlainTextResponse, JSONResponse
try:
    from mcp.server import MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from core.security import user_id_var, chat_id_var, credentials_var
from core.stage_files import cleanup_stage_ticket, reset_stage_root, stage_file_stream, sweep_expired_stage_dirs
from modules.m5_proxy_mcp import proxy_mcp_request, AuthRequiredError, _parse_and_validate_credentials
from modules.m5_providers import get_service_provider
from modules.m2_jobs_omnisearch import setup_jobs_omnisearch_mcp
from modules.m3_corporate import register_corporate_tools
from modules.m4_academic import register_academic_tools

for _echo_libs_candidate in ("/app/echo_libs", str(Path(__file__).resolve().parent.parent / "14-owui-libs")):
    if os.path.isdir(_echo_libs_candidate) and _echo_libs_candidate not in sys.path:
        sys.path.insert(0, _echo_libs_candidate)

try:
    from echo_telemetry import configure_echo_logging, EchoTraceASGIMiddleware  # noqa: E402
except ImportError:
    configure_echo_logging = None
    EchoTraceASGIMiddleware = None

if configure_echo_logging is not None:
    configure_echo_logging("echo-mcp-broker")

logger = logging.getLogger(__name__)

try:
    reset_stage_root()
except Exception as _stage_err:
    logger.warning("Échec réinitialisation staging MCP au démarrage : %s", _stage_err)

# Initialisation du serveur MCP avec protection DNS Rebinding désactivée
# (Docker interne) et compatibilité duale MCP 1.x (FastMCP.__init__) / 2.x (streamable_http_app)
_MCP_HTTP_KWARGS = {
    "json_response": True,
    "stateless_http": True,
    "transport_security": TransportSecuritySettings(
        enable_dns_rebinding_protection=False
    ),
}
try:
    mcp = MCPServer("ECHO_MCP_Broker", **_MCP_HTTP_KWARGS)
except TypeError:
    mcp = MCPServer("ECHO_MCP_Broker")

# Importation des modules pour enregistrer les outils

setup_jobs_omnisearch_mcp(mcp)
register_corporate_tools(mcp)
register_academic_tools(mcp)


@mcp.tool()
async def ping() -> str:
    """Outil de test basique pour vérifier la connectivité du Broker via MCP."""
    return "pong"

# FastMCP et Open WebUI communiquent via StreamableHTTP (et non SSE standard)
# Nous utiliserons Uvicorn pour exposer l'application ASGI générée par mcp.
try:
    app = mcp.streamable_http_app(**_MCP_HTTP_KWARGS)
except TypeError:
    app = mcp.streamable_http_app()

if EchoTraceASGIMiddleware is not None:
    app.add_middleware(EchoTraceASGIMiddleware)

# Route HTTP pour le Docker Healthcheck


async def healthcheck_ping(request):
    return PlainTextResponse("pong")
app.add_route("/ping", healthcheck_ping)

# Définition dynamique des schémas d'authentification des services MCP
SERVICE_SCHEMAS = {
    "corporate": {
        "category": "mcp_native",
        "name": "Corporate (Entreprises & BODACC)",
        "optional_only": True,
        "native_tools": ["search_french_company", "check_bodacc_announcements"],
        "account_default": "default",
        "fields": [
            {
                "id": "pappers_key",
                "label": "Clé API Pappers (Optionnelle)",
                "type": "password",
                "secret": True,
                "required": False,
                "help": "Optionnelle : clé API obtenue sur pappers.fr (Espace Développeurs).",
            },
            {
                "id": "sirene_key",
                "label": "Clé API INSEE Sirene (Optionnelle)",
                "type": "password",
                "secret": True,
                "required": False,
                "help": "Optionnelle : clé d'intégration obtenue sur api.insee.fr.",
            },
        ],
    },
    "jobs_omnisearch": {
        "category": "mcp_native",
        "name": "Emplois & Carrières (Omnisearch)",
        "optional_only": True,
        "native_tools": ["search_jobs", "get_job_details"],
        "account_default": "default",
        "fields": [
            {
                "id": "FRANCE_TRAVAIL_CLIENT_ID",
                "label": "Client ID France Travail",
                "type": "text",
                "secret": False,
                "required": False,
                "help": "Obtenu sur francetravail.io",
            },
            {
                "id": "FRANCE_TRAVAIL_CLIENT_SECRET",
                "label": "Client Secret France Travail",
                "type": "password",
                "secret": True,
                "required": False,
                "help": "Obtenu sur francetravail.io",
            },
            {
                "id": "WTTJ_ALGOLIA_API_KEY",
                "label": "Clé Algolia WTTJ (Optionnelle)",
                "type": "password",
                "secret": True,
                "required": False,
                "help": "Clé publique WTTJ (si rotation)",
            },
            {
                "id": "APEC_DATADOME_COOKIE",
                "label": "Cookie DataDome APEC (Optionnel)",
                "type": "password",
                "secret": True,
                "required": False,
                "help": "Valeur du cookie 'datadome' issu d'apec.fr (contournement défi anti-bot)",
            },
        ],
    },
    "google_workspace": {
        "category": "mcp_resident",
        "name": "Google Workspace MCP (Résident)",
        "command": "workspace-mcp",
        "optional_only": False,
        "account_default": "default",
        "fields": [
            {
                "id": "USER_GOOGLE_EMAIL",
                "label": "Email Google",
                "type": "text",
                "secret": False,
                "required": True,
                "help": "Email du compte (ex: john.doe@gmail.com)",
            },
            {
                "id": "GOOGLE_OAUTH_CLIENT_ID",
                "label": "Client ID",
                "type": "text",
                "secret": False,
                "required": True,
                "help": "ID Client OAuth2 Google",
            },
            {
                "id": "GOOGLE_OAUTH_CLIENT_SECRET",
                "label": "Client Secret",
                "type": "password",
                "secret": True,
                "required": True,
                "help": "Secret Client OAuth2 Google",
            },
            {
                "id": "GOOGLE_OAUTH_REFRESH_TOKEN",
                "label": "Refresh Token",
                "type": "password",
                "secret": True,
                "required": True,
                "help": "Généré via OAuth Playground",
            },
        ],
    },
    "microsoft_365": {
        "category": "mcp_resident",
        "name": "Microsoft 365 MCP (Résident)",
        "command": "microsoft-mcp",
        "optional_only": False,
        "account_default": "default",
        "fields": [
            {
                "id": "MICROSOFT_MCP_CLIENT_ID",
                "label": "App ID Azure",
                "type": "text",
                "secret": False,
                "required": True,
                "help": "ID de l'application enregistrée sur Azure",
            },
            {
                "id": "MICROSOFT_MCP_TENANT_ID",
                "label": "Tenant ID",
                "type": "text",
                "secret": False,
                "required": True,
                "help": "ID du Tenant (consumers, common, etc.)",
            },
        ],
    },
    "remote_mcp": {
        "category": "mcp_remote",
        "name": "Serveurs MCP Distants (HTTP/SSE)",
        "optional_only": False,
        "account_label": "Alias du serveur",
        "account_placeholder": "ex: mcp-crm, docs-interne",
        "account_default": "",
        "modal_hint": (
            "Demandez à ECHO dans le chat les valeurs à saisir pour le serveur MCP souhaité "
            "(ne lui communiquez jamais vos clés secrètes)."
        ),
        "fields": [
            {
                "id": "description",
                "label": "Rôle du serveur",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "ex: Documentation API interne ou CRM",
                "help": "Indique à l'agent quand interroger ce serveur.",
            },
            {
                "id": "url",
                "label": "URL du Serveur",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "https://mcp.exemple.fr/sse",
                "help": "Endpoint HTTP/HTTPS complet du serveur MCP distant.",
            },
            {
                "id": "transport",
                "label": "Type de Transport",
                "type": "select",
                "required": True,
                "secret": False,
                "default": "sse",
                "options": [
                    {"value": "sse", "label": "SSE (Server-Sent Events)"},
                    {"value": "streamable_http", "label": "Streamable HTTP"},
                ],
                "help": "Protocole de transport exposé par le serveur distant.",
            },
            {
                "id": "headers",
                "label": "En-têtes HTTP (optionnel)",
                "type": "kv_list",
                "required": False,
                "secret": True,
                "key_placeholder": "Authorization",
                "value_placeholder": "Bearer ...",
                "help": (
                    "Couples Clé / Valeur d'authentification envoyés au serveur distant "
                    "(chiffrés et masqués)."
                ),
            },
        ],
    },
    "stdio_mcp": {
        "category": "mcp_ephemeral",
        "name": "Serveurs MCP à la demande (npx / uvx)",
        "optional_only": False,
        "account_label": "Alias du serveur",
        "account_placeholder": "ex: fetch, postgres, github",
        "account_default": "",
        "modal_hint": (
            "Demandez à ECHO dans le chat les valeurs à saisir pour le serveur MCP souhaité "
            "(ne lui communiquez jamais vos clés secrètes)."
        ),
        "fields": [
            {
                "id": "description",
                "label": "Rôle du serveur",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "ex: Accès base PostgreSQL analytique",
                "help": "Indique à l'agent quand utiliser ce serveur MCP.",
            },
            {
                "id": "command",
                "label": "Commande",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "npx",
                "help": "Exécutable disponible dans le Broker : npx ou uvx.",
            },
            {
                "id": "args",
                "label": "Arguments",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "ex: -y @modelcontextprotocol/server-github",
                "help": "Arguments séparés par des espaces (ex: -y @scope/package).",
            },
            {
                "id": "env",
                "label": "Variables d'environnement (optionnel)",
                "type": "kv_list",
                "required": False,
                "secret": True,
                "key_placeholder": "GITHUB_PERSONAL_ACCESS_TOKEN",
                "value_placeholder": "Valeur secrète...",
                "help": (
                    "Couples Clé / Valeur injectés au démarrage du serveur MCP "
                    "(chiffrés et masqués)."
                ),
            },
        ],
    },
    "ssh": {
        "category": "orchestration",
        "name": "Serveurs SSH Distants",
        "optional_only": False,
        "account_label": "Alias du serveur",
        "account_placeholder": "ex: vps-prod, nas-local",
        "account_default": "",
        "validation_rule": "ssh_auth",
        "fields": [
            {
                "id": "description",
                "label": "Rôle du serveur",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "ex: Serveur web de production ou NAS local",
                "help": "Indique à l'agent et au menu Terminal à quoi sert cet hôte.",
            },
            {
                "id": "host",
                "label": "Hôte (IP ou Domaine)",
                "type": "text",
                "required": True,
                "secret": False,
                "help": "ex: 192.168.1.50 ou srv.exemple.fr",
            },
            {
                "id": "port",
                "label": "Port SSH",
                "type": "text",
                "required": False,
                "secret": False,
                "placeholder": "22",
                "help": "Port TCP du serveur SSH (22 par défaut).",
            },
            {
                "id": "user",
                "label": "Utilisateur SSH",
                "type": "text",
                "required": True,
                "secret": False,
                "help": "ex: ubuntu, root, debian",
            },
            {
                "id": "password",
                "label": "Mot de passe (ou passphrase)",
                "type": "password",
                "required": False,
                "secret": True,
                "help": "Mot de passe du compte SSH ou passphrase de la clé privée.",
            },
            {
                "id": "private_key",
                "label": "Clé privée SSH (PEM / OpenSSH)",
                "type": "textarea_secret",
                "required": False,
                "secret": True,
                "help": "Optionnel : coller la clé privée complète (-----BEGIN ... PRIVATE KEY-----).",
            },
            {
                "id": "certificate",
                "label": "Certificat SSH OpenSSH (optionnel)",
                "type": "textarea",
                "required": False,
                "secret": False,
                "placeholder": "ssh-ed25519-cert-v01@openssh.com AAAA...",
                "help": "Optionnel : coller le certificat public signé (*-cert.pub) associé à la clé privée.",
            },
            {
                "id": "shell",
                "label": "Type de shell distant",
                "type": "select",
                "required": False,
                "secret": False,
                "default": "auto",
                "options": [
                    {"value": "auto", "label": "Auto-détection (recommandé)"},
                    {"value": "posix", "label": "POSIX (bash / sh / zsh)"},
                    {"value": "cmd", "label": "Windows CMD (cmd.exe)"},
                    {"value": "powershell", "label": "PowerShell (Windows / pwsh)"},
                    {"value": "raw", "label": "Brut / Autre (sans wrapper)"},
                ],
                "help": "Permet de forcer l'interpréteur distant ou de laisser ECHO le détecter automatiquement.",
            },
        ],
    },
    "n8n_workflows": {
        "category": "orchestration",
        "name": "Secrets de Workflows n8n",
        "optional_only": False,
        "account_label": "Identifiant court",
        "account_placeholder": "ex: stripe, notion, slack",
        "account_default": "",
        "account_pattern": "^[A-Z0-9_]+$",
        "account_help": "Lettres, chiffres et underscores (converti automatiquement en majuscules).",
        "modal_hint": (
            "ECHO sélectionne automatiquement ce secret grâce à son rôle lors de la "
            "création d'un workflow, sans jamais voir sa valeur."
        ),
        "fields": [
            {
                "id": "description",
                "label": "Rôle du secret",
                "type": "text",
                "required": True,
                "secret": False,
                "placeholder": "ex: Clé API Stripe lecture seule",
                "help": "Permet à l'agent d'identifier ce secret sans jamais voir sa valeur.",
            },
            {
                "id": "value",
                "label": "Valeur secrète (Clé API / Token)",
                "type": "password",
                "required": True,
                "secret": True,
                "help": "Clé API ou jeton injecté côté serveur lors de l'exécution du workflow.",
            },
        ],
    },
}


async def get_schemas(request):
    return JSONResponse(SERVICE_SCHEMAS)
app.add_route("/schemas", get_schemas)


class WebUIUserMiddleware:
    """
    Middleware pur ASGI qui intercepte chaque requête entrante (y compris POST /messages de l'outil MCP)
    et extrait l'identité de l'utilisateur envoyée par Open WebUI pour l'injecter dans le contexte global.
    L'utilisation d'ASGI pur (au lieu de BaseHTTPMiddleware) est obligatoire pour ne pas bloquer les flux SSE.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            user_id = headers.get(b"x-openwebui-user-id", b"").decode("utf-8")

            if not user_id:
                user_id = headers.get(b"x-echo-user-id", b"").decode("utf-8")

            if user_id:
                user_id_var.set(user_id)

            chat_id = headers.get(b"x-openwebui-chat-id", b"").decode("utf-8")
            if not chat_id:
                chat_id = headers.get(b"x-echo-chat-id", b"").decode("utf-8")

            if chat_id:
                chat_id_var.set(chat_id)

            b64_creds = headers.get(b"x-echo-credentials", b"").decode("utf-8")
            parsed_creds = {}
            if b64_creds:
                try:
                    raw_creds = base64.b64decode(b64_creds).decode("utf-8")
                    if raw_creds:
                        try:
                            parsed_creds = json.loads(raw_creds)
                            if not isinstance(parsed_creds, dict):
                                parsed_creds = {"OAUTH2_TOKEN": str(parsed_creds)}
                        except Exception:
                            parsed_creds = {"OAUTH2_TOKEN": raw_creds}
                except Exception:
                    parsed_creds = {}
            credentials_var.set(parsed_creds)

        await self.app(scope, receive, send)


app.add_middleware(WebUIUserMiddleware)

# Nouveau routeur pour proxy_mcp


def _build_broker_exception_response(exc: Exception, service_name: str = "") -> JSONResponse:
    if isinstance(exc, AuthRequiredError):
        logger.warning(f"Erreur de prérequis Proxy MCP : {exc}")
        return JSONResponse({
            "status": "error",
            "source": "auth_required",
            "service": service_name,
            "message": str(exc),
            "setup_guide": "mcp_connectors_setup",
        }, status_code=400)

    if isinstance(exc, ValueError):
        return JSONResponse({
            "status": "error",
            "source": "validation_error",
            "service": service_name,
            "message": str(exc),
        }, status_code=400)

    logger.exception("Erreur Proxy MCP globale :")
    status_code = 500
    message = repr(exc) if not str(exc).strip() else str(exc)
    error_payload = {"status": "error", "source": "broker_internal", "message": message}

    if type(exc).__name__ == "HTTPStatusError":
        status_code = 502
        remote_status = getattr(exc.response, "status_code", "Inconnu") if hasattr(exc, "response") else "Inconnu"
        remote_url = getattr(exc.request, "url", "Inconnue") if hasattr(exc, "request") else "Inconnue"
        message = f"La cible distante ({remote_url}) a rejeté la requête avec le code {remote_status}."
        error_payload = {
            "status": "error",
            "source": "remote_server",
            "http_code": remote_status,
            "message": message,
        }

    return JSONResponse(error_payload, status_code=status_code)


async def proxy_mcp_route(request: Request):
    payload = {}
    try:
        payload = await request.json()
        result = await proxy_mcp_request(payload)
        return JSONResponse(result)
    except Exception as e:
        return _build_broker_exception_response(e, service_name=payload.get("service", ""))


async def upload_drive_route(request: Request):
    service_name = ""
    try:
        raw_meta = request.headers.get("x-echo-upload-meta", "").strip()
        if not raw_meta:
            raise ValueError("En-tête x-echo-upload-meta manquant.")
        meta = json.loads(base64.b64decode(raw_meta).decode("utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("Métadonnées x-echo-upload-meta invalides.")

        user_id = str(meta.get("user_id") or user_id_var.get() or "").strip()
        if not user_id or user_id == "anonymous":
            raise ValueError("user_id obligatoire et authentifié pour l'upload Drive.")

        service_name = str(meta.get("service") or "").strip()
        if service_name not in ("google_workspace", "microsoft_365"):
            raise ValueError(f"Service non supporté pour /upload_drive : {service_name}")

        creds_hdr = request.headers.get("x-echo-credentials", "").strip()
        creds_str = base64.b64decode(creds_hdr).decode("utf-8") if creds_hdr else (credentials_var.get() or "")
        _, credentials = _parse_and_validate_credentials(service_name, creds_str)

        provider = get_service_provider(service_name)
        result = await provider.upload_file_stream(
            user_id=user_id,
            chat_id=str(meta.get("chat_id") or chat_id_var.get() or ""),
            credentials=credentials,
            byte_stream=request.stream(),
            filename=str(meta.get("filename") or ""),
            total_size=int(meta.get("total_size") or 0),
            mime_type=str(meta.get("mime_type") or "application/octet-stream"),
            folder_id=meta.get("folder_id"),
            overwrite_file_id=meta.get("overwrite_file_id"),
            convert_to_native=bool(meta.get("convert_to_native", False)),
            conflict_behavior=str(meta.get("conflict_behavior") or "replace"),
            account_id=meta.get("account_id"),
        )
        return JSONResponse(result)
    except Exception as e:
        return _build_broker_exception_response(e, service_name=service_name)


async def stage_file_route(request: Request):
    try:
        raw_meta = request.headers.get("x-echo-stage-meta", "").strip()
        if not raw_meta:
            raise ValueError("En-tête x-echo-stage-meta manquant.")
        meta = json.loads(base64.b64decode(raw_meta).decode("utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("Métadonnées x-echo-stage-meta invalides.")

        user_id = str(meta.get("user_id") or user_id_var.get() or "").strip()
        if not user_id or user_id == "anonymous":
            raise ValueError("user_id obligatoire et authentifié pour le staging.")

        sweep_expired_stage_dirs()
        res = await stage_file_stream(
            user_id=user_id,
            byte_stream=request.stream(),
            filename=str(meta.get("filename") or ""),
            total_size=int(meta.get("total_size") or 0),
        )
        return JSONResponse(res)
    except Exception as e:
        return _build_broker_exception_response(e)


async def delete_stage_file_route(request: Request):
    try:
        ticket_id = str(request.path_params.get("ticket_id") or "")
        user_id = str(request.headers.get("x-openwebui-user-id") or user_id_var.get() or "").strip()
        cleanup_stage_ticket(user_id, ticket_id)
        return JSONResponse({"status": "ok"})
    except Exception as e:
        return _build_broker_exception_response(e)


app.add_route("/proxy_mcp", proxy_mcp_route, methods=["POST"])
app.add_route("/upload_drive", upload_drive_route, methods=["POST"])
app.add_route("/stage_file", stage_file_route, methods=["POST"])
app.add_route("/stage_file/{ticket_id}", delete_stage_file_route, methods=["DELETE"])

if __name__ == "__main__":
    # Démarrage du serveur sur le port 8000
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=True)
