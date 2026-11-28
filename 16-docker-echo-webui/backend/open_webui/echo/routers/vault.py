# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Vault & Identity Router
author: Wilfried BARNAVON
version: 6.26.6.1
description: Routeur FastAPI pour coffre chiffré et identités LLM (/echo/v1/vault).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.26.6.1: Filtrage de user_required_instructions dans GET /schemas.
# 6.26.5.1: Contrat C3 Vault (retrait /status, list_vault_entries_safe, modes create/update/upsert).
# 6.21.9.1: Réutilisation du client HTTP mutualisé echo_http._get_global_client() dans get_vault_schemas.
# 6.6.9.1: Déportation asyncio.to_thread sur les accès SQLite et chiffrement du coffre.
# 6.5.3.1: Ajout du catalogue GET /echo/v1/vault/schemas (connecteurs MCP/Vault).

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from open_webui.echo.identity_bridge import ensure_user_identity_db
from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.utils.auth import get_verified_user

ensure_echo_sys_path()
try:
    from echo_http import _get_global_client  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
    from echo_paths import sanitize_echo_id  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_http import _get_global_client  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
    from echo_paths import sanitize_echo_id  # type: ignore

log = logging.getLogger(__name__)

router = APIRouter()


class VaultSecretPayload(BaseModel):
    service: str
    account_id: str
    secret: str
    mode: Literal["upsert", "create", "update"] = "upsert"
    clear_fields: list[str] = Field(default_factory=list)


def _list_vault_secrets_sync(user_id: str, user_email: str, user_name: str) -> dict[str, Any]:
    ensure_user_identity_db(user_id, user_email, user_name)

    safe_uid = sanitize_echo_id(user_id)
    sm = EchoStateManager(user_id=safe_uid)
    items = sm.list_vault_entries_safe()
    return {"items": items, "count": len(items)}


def _save_vault_secret_sync(
    user_id: str,
    user_email: str,
    user_name: str,
    service: str,
    account_id: str,
    secret: str,
    mode: str = "upsert",
    clear_fields: Optional[list[str]] = None,
) -> None:
    ensure_user_identity_db(user_id, user_email, user_name)
    safe_uid = sanitize_echo_id(user_id)
    sm = EchoStateManager(user_id=safe_uid)
    if mode == "create":
        if sm.has_vault_credential(service, account_id):
            raise ValueError(
                f"CONFLICT:L'identifiant '{account_id}' existe déjà pour '{service}'. "
                "Utilisez « Modifier » pour le mettre à jour."
            )
        sm.save_vault_credential(service, account_id, secret, raise_on_error=True)
    elif mode == "update":
        sm.merge_vault_credential_update(service, account_id, secret, clear_fields=clear_fields)
    else:
        sm.save_vault_credential(service, account_id, secret, raise_on_error=True)


def _delete_vault_secret_sync(
    user_id: str,
    user_email: str,
    user_name: str,
    clean_service: str,
    clean_account: str,
) -> None:
    ensure_user_identity_db(user_id, user_email, user_name)
    safe_uid = sanitize_echo_id(user_id)
    sm = EchoStateManager(user_id=safe_uid)
    sm.delete_vault_credential(clean_service, clean_account, raise_on_error=True)


@router.get("/secrets")
async def list_vault_secrets(
    user=Depends(get_verified_user),
):
    """Liste les identifiants de compte stockés dans le coffre chiffré sans jamais retourner les secrets."""
    user_email = getattr(user, "email", "")
    user_name = getattr(user, "name", "")
    content = await asyncio.to_thread(_list_vault_secrets_sync, user.id, user_email, user_name)
    return JSONResponse(content=content)


@router.put("/secrets")
async def save_vault_secret(
    payload: VaultSecretPayload,
    user=Depends(get_verified_user),
):
    """Chiffre en AES-256-GCM et persiste un secret dans identity_vault."""
    service = payload.service.strip()
    account_id = payload.account_id.strip()
    secret = payload.secret

    if not service or not account_id:
        raise HTTPException(status_code=400, detail="Les champs 'service' et 'account_id' sont obligatoires.")

    user_email = getattr(user, "email", "")
    user_name = getattr(user, "name", "")

    try:
        await asyncio.to_thread(
            _save_vault_secret_sync,
            user.id,
            user_email,
            user_name,
            service,
            account_id,
            secret,
            payload.mode,
            payload.clear_fields,
        )
    except ValueError as val_err:
        msg = str(val_err)
        if msg.startswith("CONFLICT:"):
            raise HTTPException(status_code=409, detail=msg[len("CONFLICT:"):])
        raise HTTPException(status_code=400, detail=msg)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Entrée '{account_id}' introuvable pour '{service}'.")
    except RuntimeError as re_err:
        log.error("Clé de chiffrement coffre manquante ou invalide: %s", re_err)
        raise HTTPException(
            status_code=503,
            detail="Chiffrement indisponible (clé ECHO_VAULT_ENCRYPTION_KEY non configurée).",
        )
    except Exception as e:
        log.error("Erreur chiffrement coffre: %s", e)
        raise HTTPException(status_code=500, detail=f"Erreur lors de la persistance du secret : {e}")

    return JSONResponse(content={
        "success": True,
        "service": service,
        "account_id": account_id,
    })


@router.delete("/secrets/{service}/{account_id}")
async def delete_vault_secret(
    service: str,
    account_id: str,
    user=Depends(get_verified_user),
):
    """Supprime une entrée du coffre d'identités chiffré."""
    clean_service = service.strip()
    clean_account = account_id.strip()

    user_email = getattr(user, "email", "")
    user_name = getattr(user, "name", "")
    try:
        await asyncio.to_thread(
            _delete_vault_secret_sync,
            user.id,
            user_email,
            user_name,
            clean_service,
            clean_account,
        )
    except Exception as e:
        log.error("Erreur suppression coffre: %s", e)
        raise HTTPException(status_code=500, detail=f"Erreur lors de la suppression du secret : {e}")

    return JSONResponse(content={
        "success": True,
        "service": clean_service,
        "account_id": clean_account,
    })


@router.get("/schemas")
async def get_vault_schemas(user=Depends(get_verified_user)):
    """Relaye les schémas d'authentification du Broker MCP vers l'UI."""
    broker_url = os.getenv(
        "ECHO_MCP_BROKER_URL", "http://echo-mcp-broker:8000"
    ).rstrip("/")
    try:
        client = await _get_global_client()
        resp = await client.get(f"{broker_url}/schemas", timeout=3.0)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                sanitized = {
                    svc: (
                        {
                            k: v
                            for k, v in schema.items()
                            if k != "user_required_instructions"
                        }
                        if isinstance(schema, dict)
                        else schema
                    )
                    for svc, schema in data.items()
                }
                return JSONResponse(
                    content={
                        "broker_available": True,
                        "schemas": sanitized,
                    }
                )
    except Exception as exc:
        log.debug("Broker MCP indisponible pour /schemas: %s", exc)
    return JSONResponse(content={"broker_available": False, "schemas": {}})
