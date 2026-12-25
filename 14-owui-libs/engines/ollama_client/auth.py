# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Ollama Client Auth & Discovery
author: Wilfried BARNAVON
version: 6.63.1.1
description: Validation SSRF, résolution des identifiants/modèles et cache métadonnées Ollama (/api/tags, /api/show).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.63.1.1: Ajout d'async_validate_ollama_base_url() via asyncio.to_thread et paramétrage engine_id dans resolve_ollama_credentials().
# 6.62.6.1: Mutualisation des sondes /api/tags et /api/show sur echo_http._get_global_client().
# 6.61.3.1: Suppression de resolve_ollama_model_tag() et _OPTIONAL_ROLE_OPTIONS (sélection dynamique par model_id).
# 6.59.4.1: Extension stricte de resolve_ollama_model_tag() aux rôles optionnels STT/TTS/image_gen sans repli sur zephyr.
# 6.58.0.1: Création validation SSRF, cascade modèles 5 paliers, probe /api/tags et cache /api/show engine_kv.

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


def validate_ollama_base_url(raw_url: str, *, resolve_dns: bool = True) -> tuple[bool, str, str]:
    """Valide une URL Ollama distante contre les cibles locales/internes (anti-SSRF)."""
    candidate = str(raw_url or "").strip()
    if not candidate:
        return False, "URL du serveur Ollama requise.", ""
    if has_crlf(candidate):
        return False, "URL Ollama invalide (caractères de contrôle interdits).", ""

    parsed = urlsplit(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, "Seuls les schémas http:// et https:// sont autorisés.", ""
    if parsed.username is not None or parsed.password is not None:
        return False, "Les identifiants intégrés dans l'URL (userinfo) sont interdits.", ""
    if parsed.query or parsed.fragment:
        return False, "Les paramètres de requête ou fragments dans l'URL Ollama sont interdits.", ""

    try:
        port = parsed.port
    except ValueError:
        return False, "Port invalide dans l'URL Ollama.", ""

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "Hôte manquant dans l'URL Ollama.", ""
    if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.startswith("echo-"):
        return False, f"Hôte interne interdit pour Ollama : {host}.", ""

    # Validation IP directe ou résolution DNS complète.
    direct_ip: Optional[_IPAddress] = None
    try:
        direct_ip = ipaddress.ip_address(host)
    except ValueError:
        direct_ip = None

    if direct_ip is not None:
        if _is_blocked_ip(direct_ip):
            return False, f"Adresse IP interdite pour Ollama : {direct_ip}.", ""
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
    path = parsed.path.rstrip("/")
    return True, "", f"{scheme}://{netloc}{path}"


async def async_validate_ollama_base_url(raw_url: str, *, resolve_dns: bool = True) -> tuple[bool, str, str]:
    """Version asynchrone (threadpool) de validate_ollama_base_url pour éviter de bloquer l'event loop."""
    return await asyncio.to_thread(validate_ollama_base_url, raw_url, resolve_dns=resolve_dns)


def resolve_ollama_credentials(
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


def build_ollama_headers(api_key: str) -> dict[str, str]:
    """Construit les en-têtes HTTP JSON avec Bearer optionnel."""
    headers = {"Content-Type": "application/json"}
    clean_key = str(api_key or "").strip()
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"
    return headers


async def probe_ollama_tags(
    base_url: str,
    api_key: str,
    *,
    http_client: Optional[httpx.AsyncClient] = None,
    timeout: float = 15.0,
) -> tuple[bool, str, list[str]]:
    """Sonde GET /api/tags sans suivre de redirection et retourne les tags disponibles."""
    url = f"{base_url.rstrip('/')}/api/tags"
    headers = build_ollama_headers(api_key)
    client = http_client if http_client is not None else await _get_global_client()
    try:
        resp = await client.get(url, headers=headers, follow_redirects=False, timeout=timeout)
    except httpx.TimeoutException:
        return False, "Délai d'attente dépassé lors de la connexion au serveur Ollama.", []
    except httpx.HTTPError as exc:
        return False, f"Erreur réseau vers le serveur Ollama : {exc}", []

    if resp.status_code in (401, 403):
        suffix = " (aucune clé API configurée)" if not str(api_key or "").strip() else " (clé API rejetée)"
        return False, f"Authentification refusée par Ollama (HTTP {resp.status_code}){suffix}.", []
    if 300 <= resp.status_code < 400:
        return False, f"Redirection HTTP {resp.status_code} refusée sur {url}.", []
    if resp.status_code != 200:
        return False, f"Réponse inattendue de /api/tags (HTTP {resp.status_code}).", []

    try:
        payload = orjson.loads(resp.content)
    except ValueError:
        return False, "Réponse JSON invalide reçue de /api/tags.", []

    names: list[str] = []
    if isinstance(payload, dict) and isinstance(payload.get("models"), list):
        for item in payload["models"]:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("model") or "").strip()
                if name:
                    names.append(name)
    return True, "", names


def parse_show_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    """Extrait context_length, capabilities et thinking_values depuis une réponse /api/show."""
    context_length = 0
    model_info = raw.get("model_info") if isinstance(raw, dict) else None
    if isinstance(model_info, dict):
        for k, v in model_info.items():
            if isinstance(k, str) and k.endswith(".context_length") and isinstance(v, int) and not isinstance(v, bool):
                if v > context_length:
                    context_length = v

    raw_caps = raw.get("capabilities") if isinstance(raw, dict) else None
    capabilities = [
        str(c).strip().lower()
        for c in (raw_caps if isinstance(raw_caps, list) else [])
        if isinstance(c, str) and str(c).strip()
    ]

    thinking_values: Optional[list[Union[bool, str]]] = None
    raw_thinking = raw.get("thinking") if isinstance(raw, dict) else None
    if isinstance(raw_thinking, dict) and isinstance(raw_thinking.get("values"), list):
        thinking_values = [v for v in raw_thinking["values"] if isinstance(v, (bool, str))]

    return {
        "context_length": context_length,
        "capabilities": capabilities,
        "thinking_values": thinking_values,
    }


def get_cached_model_meta(
    db: EngineDbStore,
    user_id: str,
    model_tag: str,
    *,
    allow_stale: bool = False,
) -> Optional[dict[str, Any]]:
    """Lit les métadonnées /api/show mises en cache dans engine_kv."""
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
    """Persiste les métadonnées /api/show avec horodatage dans engine_kv."""
    if not model_tag:
        return
    record = dict(meta or {})
    record["fetched_at"] = time.time()
    db.set_kv(user_id, f"{_META_KV_PREFIX}{model_tag}", orjson.dumps(record).decode("utf-8"))


async def fetch_and_cache_model_meta(
    db: EngineDbStore,
    user_id: str,
    base_url: str,
    api_key: str,
    model_tag: str,
    *,
    http_client: Optional[httpx.AsyncClient] = None,
    timeout: float = 15.0,
) -> Optional[dict[str, Any]]:
    """Interroge POST /api/show (best-effort) et met le résultat en cache dans engine_kv."""
    if not base_url or not model_tag:
        return None
    url = f"{base_url.rstrip('/')}/api/show"
    headers = build_ollama_headers(api_key)
    payload_bytes = orjson.dumps({"model": model_tag})
    client = http_client if http_client is not None else await _get_global_client()
    try:
        resp = await client.post(url, content=payload_bytes, headers=headers, follow_redirects=False, timeout=timeout)
        if resp.status_code != 200:
            return None
        raw = orjson.loads(resp.content)
        if not isinstance(raw, dict):
            return None
        meta = parse_show_metadata(raw)
        save_model_meta(db, user_id, model_tag, meta)
        return meta
    except Exception:
        return None
