# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO OpenAI Compatible Auth & Discovery
author: Wilfried BARNAVON
version: 6.63.1.1
description: Validation SSRF, résolution des identifiants/modèles, sonde /models et cache engine_kv pour le moteur compatible OpenAI.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.63.1.1: Ajout d'async_validate_openai_base_url() via asyncio.to_thread et paramétrage engine_id dans resolve_openai_credentials().
# 6.62.6.1: Mutualisation de la sonde /models sur echo_http._get_global_client().
# 6.61.3.1: Suppression de resolve_openai_model_tag() et _OPTIONAL_ROLE_OPTIONS (sélection dynamique par model_id).
# 6.59.5.1: Création validation SSRF, cascade modèles 5 paliers + 3 rôles média stricts, sonde GET /models et cache engine_kv.

import asyncio
import ipaddress
import socket
import time
from typing import Any, Optional, Union
from urllib.parse import urlsplit

import httpx
import orjson
from echo_http import _get_global_client

from ..engine_db import EngineDbStore
from .constants import ENGINE_ID, MODEL_META_TTL_SEC

_BLOCKED_HOSTNAMES: frozenset[str] = frozenset({"localhost", "host.docker.internal"})
_BLOCKED_SUBNETS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.20.40.0/24", "10.20.50.0/24", "10.20.60.0/24", "10.20.70.0/24")
)
_META_KV_PREFIX = "model_meta:"

_IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def has_crlf(value: str) -> bool:
    """Détecte la présence de caractères de retour chariot ou saut de ligne."""
    return "\r" in value or "\n" in value


def _is_blocked_ip(addr: _IPAddress) -> bool:
    ip = addr.ipv4_mapped if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None else addr
    if (
        ip.is_loopback
        or ip.is_unspecified
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
    ):
        return True
    return any(ip in subnet for subnet in _BLOCKED_SUBNETS if ip.version == subnet.version)


def validate_openai_base_url(raw_url: str, *, resolve_dns: bool = True) -> tuple[bool, str, str]:
    """Valide une URL d'API compatible OpenAI contre les cibles locales/internes (anti-SSRF)."""
    candidate = str(raw_url or "").strip()
    if not candidate:
        return False, "URL de base de l'API OpenAI compatible requise.", ""
    if has_crlf(candidate):
        return False, "URL invalide (caractères de contrôle interdits).", ""

    parsed = urlsplit(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, "Seuls les schémas http:// et https:// sont autorisés.", ""
    if parsed.username is not None or parsed.password is not None:
        return False, "Les identifiants intégrés dans l'URL (userinfo) sont interdits.", ""
    if parsed.query or parsed.fragment:
        return False, "Les paramètres de requête ou fragments dans l'URL sont interdits.", ""

    try:
        port = parsed.port
    except ValueError:
        return False, "Port invalide dans l'URL.", ""

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "Hôte manquant dans l'URL.", ""
    if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.startswith("echo-"):
        return False, f"Hôte interne interdit : {host}.", ""

    # Validation IP directe ou résolution DNS complète.
    direct_ip: Optional[_IPAddress] = None
    try:
        direct_ip = ipaddress.ip_address(host)
    except ValueError:
        direct_ip = None

    if direct_ip is not None:
        if _is_blocked_ip(direct_ip):
            return False, f"Adresse IP interdite : {direct_ip}.", ""
    elif resolve_dns:
        target_port = port if port is not None else (443 if scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, target_port, type=socket.SOCK_STREAM)
        except OSError:
            return False, f"Résolution DNS impossible pour {host}.", ""
        if not infos:
            return False, f"Résolution DNS impossible pour {host}.", ""
        for info in infos:
            ip_str = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(ip_str)
            except ValueError:
                return False, f"Adresse résolue invalide pour {host}.", ""
            if _is_blocked_ip(resolved_ip):
                return False, f"L'hôte {host} résout vers une adresse interdite ({resolved_ip}).", ""

    host_fmt = f"[{host}]" if ":" in host else host
    netloc = f"{host_fmt}:{port}" if port is not None else host_fmt
    # Retire uniquement le slash terminal pour préserver un éventuel suffixe /v1.
    path = parsed.path.rstrip("/")
    return True, "", f"{scheme}://{netloc}{path}"


async def async_validate_openai_base_url(raw_url: str, *, resolve_dns: bool = True) -> tuple[bool, str, str]:
    """Version asynchrone (threadpool) de validate_openai_base_url pour éviter de bloquer l'event loop."""
    return await asyncio.to_thread(validate_openai_base_url, raw_url, resolve_dns=resolve_dns)


def build_openai_endpoint(base_url: str, path: str) -> str:
    """Assemble base_url (sans slash terminal) et path (avec slash initial)."""
    clean_base = str(base_url or "").strip().rstrip("/")
    raw_path = str(path or "").strip()
    clean_path = raw_path if raw_path.startswith("/") else f"/{raw_path}"
    return f"{clean_base}{clean_path}"


def resolve_openai_credentials(
    user_id: str,
    credentials: Optional[dict[str, Any]] = None,
    users_root: Optional[str] = None,
    *,
    engine_id: str = ENGINE_ID,
) -> tuple[str, str]:
    """Retourne (base_url, api_key) depuis le dict fourni ou identity.db::engine_credentials."""
    creds = credentials
    if creds is None:
        try:
            from echo_state_manager import EchoStateManager

            rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials(engine_id)
            if rec and rec.get("enabled", True) and isinstance(rec.get("credentials"), dict):
                creds = rec["credentials"]
            else:
                creds = {}
        except Exception:
            creds = {}
    if not isinstance(creds, dict):
        return "", ""
    base_url = str(creds.get("base_url") or "").strip().rstrip("/")
    api_key = str(creds.get("api_key") or "").strip()
    return base_url, api_key


def build_openai_headers(api_key: str) -> dict[str, str]:
    """Construit les en-têtes HTTP JSON avec Bearer optionnel."""
    headers = {"Content-Type": "application/json"}
    clean_key = str(api_key or "").strip()
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"
    return headers


async def probe_openai_models(
    base_url: str,
    api_key: str,
    *,
    http_client: Any = None,
    timeout: float = 15.0,
) -> tuple[bool, str, list[str]]:
    """Sonde GET /models sans suivre de redirection et extrait la liste des IDs."""
    url = build_openai_endpoint(base_url, "/models")
    headers = build_openai_headers(api_key)
    client = http_client if http_client is not None else await _get_global_client()
    try:
        resp = await client.get(url, headers=headers, follow_redirects=False, timeout=timeout)
    except httpx.TimeoutException:
        return False, "Délai d'attente dépassé lors de la connexion au endpoint compatible OpenAI.", []
    except httpx.HTTPError as exc:
        return False, f"Erreur réseau vers le endpoint compatible OpenAI : {exc}", []

    if resp.status_code in (401, 403):
        suffix = " (aucune clé API configurée)" if not str(api_key or "").strip() else " (clé API rejetée)"
        return False, f"Authentification refusée par l'API (HTTP {resp.status_code}){suffix}.", []
    if 300 <= resp.status_code < 400:
        return False, f"Redirection HTTP {resp.status_code} refusée sur {url}.", []
    if resp.status_code != 200:
        return False, f"Réponse inattendue de /models (HTTP {resp.status_code}).", []

    try:
        payload = orjson.loads(resp.content)
    except ValueError:
        return False, "Réponse JSON invalide reçue de /models.", []

    items: Optional[list[Any]] = None
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        items = payload["data"]
    elif isinstance(payload, list):
        items = payload

    ids: list[str] = []
    if items is not None:
        for item in items:
            if isinstance(item, dict):
                model_id = str(item.get("id") or "").strip()
                if model_id:
                    ids.append(model_id)
            elif isinstance(item, str):
                model_id = item.strip()
                if model_id:
                    ids.append(model_id)
    return True, "", ids


def get_cached_model_meta(
    db: EngineDbStore,
    user_id: str,
    model_tag: str,
    *,
    allow_stale: bool = False,
) -> Optional[dict[str, Any]]:
    """Lit les métadonnées modèle mises en cache dans engine_kv."""
    if not model_tag:
        return None
    raw_str = db.get_kv(user_id, f"{_META_KV_PREFIX}{model_tag}")
    if not raw_str:
        return None
    try:
        parsed = orjson.loads(raw_str)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    if not allow_stale:
        fetched_at = parsed.get("fetched_at")
        if not isinstance(fetched_at, (int, float)) or (time.time() - float(fetched_at)) > MODEL_META_TTL_SEC:
            return None
    return parsed


def save_model_meta(db: EngineDbStore, user_id: str, model_tag: str, meta: dict[str, Any]) -> None:
    """Persiste les métadonnées modèle avec horodatage dans engine_kv."""
    if not model_tag:
        return
    record = dict(meta or {})
    record["fetched_at"] = time.time()
    db.set_kv(user_id, f"{_META_KV_PREFIX}{model_tag}", orjson.dumps(record).decode("utf-8"))
