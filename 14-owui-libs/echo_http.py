# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo Http
author: Wilfried BARNAVON
version: 7.0.0.1
description: Client HTTP bas niveau (H2). Utilisation de l'UA furtif global.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-04 — Durcissement anti-SSRF via echo_net_safety (délégation is_safe_public_url, Option A load_image_as_base64 avec get_ssrf_safe_httpx_client follow_redirects=False + boucle manuelle bornée revalidée par saut + assert_identity_encoding + constantes nommées, follow_redirects=False explicite sur get_internal_http_client).
# 6.62.6.1: Indexation de _get_global_client par event loop (WeakKeyDictionary + RLock) et follow_redirects=False explicite.
# 6.54.1.1: Propagation automatique de l'en-tête W3C traceparent sur les requêtes HTTP internes.
# 6.43.14.1: Ajout du pool HTTP/1.1 interne mutualisé par boucle événementielle get_internal_http_client().
# 6.37.0.1: Paramètre optionnel locale dans get_stealth_headers pour Accept-Language dynamique via echo_i18n.
import asyncio
import mimetypes
import os
import threading
import httpx
import pybase64
import time
import weakref
from urllib.parse import urljoin, urlparse, unquote
from typing import Any, Dict, Optional
from echo_constants import (
    ECHO_ALLOWED_DOMAINS,
    ECHO_HTTP_CLIENT_TIMEOUT,
    ECHO_HTTP_KEEPALIVE_EXPIRY,
    ECHO_HTTP_MAX_CONNECTIONS,
    ECHO_HTTP_MAX_KEEPALIVE,
    ECHO_STEALTH_USER_AGENT,
)
from echo_net_safety import (
    SSRF_DEFAULT_MAX_REDIRECTS,
    SSRF_DEFAULT_TIMEOUT_SEC,
    SSRF_REDIRECT_STATUS_CODES,
    assert_identity_encoding,
    async_validate_url,
    get_ssrf_safe_httpx_client,
)
from echo_paths import extract_clean_filename, resolve_extended_file_path
try:
    from echo_i18n import build_accept_language, get_default_locale
except ImportError:
    def get_default_locale() -> str:
        return "en-US"

    def build_accept_language(bcp47: str) -> str:
        return "en-US,en;q=0.9"


IMAGE_FETCH_TIMEOUT_SEC: float = SSRF_DEFAULT_TIMEOUT_SEC
IMAGE_FETCH_CHUNK_BYTES: int = 65536
IMAGE_FETCH_MAX_BYTES_DEFAULT: int = 30 * 1024 * 1024
IMAGE_FETCH_MAX_REDIRECTS: int = SSRF_DEFAULT_MAX_REDIRECTS
IMAGE_FETCH_REDIRECT_STATUS_CODES: frozenset[int] = SSRF_REDIRECT_STATUS_CODES
IMAGE_FETCH_ACCEPT_ENCODING: str = "identity"


class FatalAPIError(Exception):
    """Erreur API fatale (ex: 400 Bad Request) ne nécessitant aucun backoff réseau."""
    pass


_GLOBAL_HTTP_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = weakref.WeakKeyDictionary()
_GLOBAL_HTTP_LOCK = threading.RLock()
_SHARED_ASYNC_CLIENT: Optional[httpx.AsyncClient] = None
_LAST_CLIENT_ACCESS: float = 0.0


async def _get_global_client(
    timeout: int = None,
    max_connections: int = None,
    max_keepalive: int = None,
    keepalive_expiry: int = None
) -> httpx.AsyncClient:
    """Gestionnaire de client HTTP/2 STRICT (Mutualisé, indexé par event loop)."""
    global _SHARED_ASYNC_CLIENT, _LAST_CLIENT_ACCESS

    timeout = timeout or ECHO_HTTP_CLIENT_TIMEOUT
    max_connections = max_connections or ECHO_HTTP_MAX_CONNECTIONS
    max_keepalive = max_keepalive or ECHO_HTTP_MAX_KEEPALIVE
    keepalive_expiry = keepalive_expiry or ECHO_HTTP_KEEPALIVE_EXPIRY

    now = time.time()
    loop = asyncio.get_running_loop()
    with _GLOBAL_HTTP_LOCK:
        client = _GLOBAL_HTTP_CLIENTS.get(loop)
        if client is None or client.is_closed:
            limits = httpx.Limits(
                max_keepalive_connections=max_keepalive,
                max_connections=max_connections,
                keepalive_expiry=keepalive_expiry,
            )
            client = httpx.AsyncClient(
                timeout=timeout,
                limits=limits,
                http2=True,
                follow_redirects=False,
            )
            _GLOBAL_HTTP_CLIENTS[loop] = client
        _SHARED_ASYNC_CLIENT = client
        _LAST_CLIENT_ACCESS = now
        return client


_INTERNAL_HTTP_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = weakref.WeakKeyDictionary()
_INTERNAL_HTTP_LOCK = threading.RLock()


async def _inject_trace_headers(request: httpx.Request) -> None:
    """Injecte les en-têtes W3C traceparent et corrélation ECHO s'ils sont absents."""
    try:
        from echo_telemetry import build_propagation_headers
    except ImportError:
        return
    for k, v in build_propagation_headers().items():
        if k not in request.headers:
            request.headers[k] = v


def get_internal_http_client() -> httpx.AsyncClient:
    """Pool HTTP/1.1 mutualisé (http2=False, keepalive_expiry=30.0) dédié aux RPC Docker internes, indexé par event loop."""
    loop = asyncio.get_running_loop()
    with _INTERNAL_HTTP_LOCK:
        client = _INTERNAL_HTTP_CLIENTS.get(loop)
        if client is None or client.is_closed:
            limits = httpx.Limits(
                max_keepalive_connections=ECHO_HTTP_MAX_KEEPALIVE,
                max_connections=ECHO_HTTP_MAX_CONNECTIONS,
                keepalive_expiry=30.0,
            )
            client = httpx.AsyncClient(
                timeout=30.0,
                limits=limits,
                http2=False,
                follow_redirects=False,
                event_hooks={"request": [_inject_trace_headers]},
            )
            _INTERNAL_HTTP_CLIENTS[loop] = client
        return client


def get_stealth_headers(
    url: Optional[str] = None,
    locale: Optional[str] = None,
) -> Dict[str, str]:
    """Génère des en-têtes HTTP de haute fidélité pour simuler un navigateur réel (Stealth)."""
    headers = {
        "User-Agent": ECHO_STEALTH_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": build_accept_language(locale or get_default_locale()),
        "Cache-Control": "max-age=0",
        "sec-ch-ua": '"Chromium";v="142", "Not_A Brand";v="24", "Google Chrome";v="142"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "image",
        "sec-fetch-mode": "no-cors",
        "sec-fetch-site": "cross-site",
        "sec-fetch-user": "?1",
        "Upgrade-Insecure-Requests": "1",
        "DNT": "1"
    }
    if url:
        parsed = urlparse(url)
        headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
        headers["Host"] = parsed.netloc
        if any(x in parsed.netloc for x in ["wikimedia", "wikipedia"]):
            headers["sec-fetch-dest"] = "document"
            headers["sec-fetch-mode"] = "navigate"
            headers["sec-fetch-site"] = "none"
            headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8"
    return headers


def _resolve_allowed_domain_filter() -> Optional[list[str]]:
    """Retourne la liste blanche de domaines configurée, ou None si ECHO_ALLOWED_DOMAINS == '*'."""
    if ECHO_ALLOWED_DOMAINS == "*":
        return None
    return [d.strip().lower() for d in ECHO_ALLOWED_DOMAINS.split(",") if d.strip()] or None


async def is_safe_public_url(url: str) -> bool:
    """Vérifie de manière asynchrone si l'URL pointe vers un réseau public autorisé (Protection SSRF IPv4/IPv6)."""
    try:
        return bool(
            await async_validate_url(
                url,
                allow_local=False,
                filter_list=_resolve_allowed_domain_filter(),
            )
        )
    except Exception:
        return False


def sniff_image_mime(data: bytes, content_type: str = "", url_or_path: str = "") -> Optional[str]:
    """Détecte et valide le type MIME réel d'une image par ses magic bytes, en-tête Content-Type ou extension."""
    if data:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if data.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        if data.startswith(b"BM"):
            return "image/bmp"
        if data.startswith((b"\x00\x00\x01\x00", b"\x00\x00\x02\x00")):
            return "image/x-icon"
        if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis", b"mif1"):
            return "image/avif"
        head_txt = data[:512].lstrip().lower()
        if head_txt.startswith(b"<!doctype html") or head_txt.startswith(b"<html"):
            return None
        if b"<svg" in head_txt:
            return "image/svg+xml"

    clean_ct = (content_type or "").split(";")[0].strip().lower()
    if clean_ct.startswith("image/"):
        return clean_ct

    if url_or_path and not clean_ct.startswith("text/html"):
        clean_path = urlparse(url_or_path).path if "://" in url_or_path else url_or_path
        guessed, _ = mimetypes.guess_type(clean_path)
        if guessed and guessed.startswith("image/"):
            return guessed

    return None


def extract_url_filename(url: str, mime: str = "image/png") -> str:
    """Extrait un nom de fichier propre et doté d'une extension cohérente depuis une URL."""
    ext_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/svg+xml": ".svg",
        "image/bmp": ".bmp",
        "image/x-icon": ".ico",
        "image/avif": ".avif",
    }
    default_ext = ext_map.get((mime or "").lower(), ".png")
    try:
        path = unquote(urlparse(url).path or "")
        base = os.path.basename(path.rstrip("/")).strip()
        base = "".join(c for c in base if c not in '<>:"/\\|?*')
        if base:
            _, ext = os.path.splitext(base)
            if not ext:
                base += default_ext
            return base
    except Exception:
        pass
    return f"image_distante{default_ext}"


async def load_image_as_base64(
    target: str,
    user_id: str,
    chat_id: Optional[str] = None,
    workspace: Optional[str] = None,
    max_bytes: int = IMAGE_FETCH_MAX_BYTES_DEFAULT,
    disallow_svg: bool = False,
) -> Dict[str, Any]:
    """
    Charge une image locale (Codex/Workspace/Vault) ou distante (HTTP/HTTPS anti-SSRF)
    et l'encode en Base64 via pybase64 sans passer par le contexte du LLM.
    """
    clean_target = (target or "").strip()
    if not clean_target:
        return {"ok": False, "error_code": "empty_target", "error": "Cible d'image vide."}

    is_url = clean_target.lower().startswith(("http://", "https://"))
    if not is_url and (clean_target.startswith("/") or (len(clean_target) > 1 and clean_target[1] == ":")):
        return {
            "ok": False,
            "is_url": False,
            "error_code": "forbidden_path",
            "error": "Sécurité : Accès restreint.",
        }

    # Sécurité SSRF (Option A) :
    # (a) Une <iframe> sandboxée côté UI ne protège que le client navigateur (DOM/XSS)
    #     et ne protège en rien le backend contre un SSRF vers le réseau interne ou les métadonnées cloud.
    # (b) follow_redirects=False demeure strictement actif sur get_ssrf_safe_httpx_client afin
    #     d'empêcher le client HTTP de suivre aveuglément une redirection 3xx vers une cible privée.
    # (c) La boucle ci-dessous borne manuellement les redirections à IMAGE_FETCH_MAX_REDIRECTS sauts
    #     et réapplique la validation SSRF ainsi que le DNS pinning sur chaque URL cible.
    if is_url:
        allowed_filter = _resolve_allowed_domain_filter()
        current_url = clean_target
        content_type = ""
        raw_bytes = b""
        try:
            for hop in range(IMAGE_FETCH_MAX_REDIRECTS + 1):
                if not await is_safe_public_url(current_url):
                    return {
                        "ok": False,
                        "is_url": True,
                        "error_code": "ssrf_blocked",
                        "error": "Sécurité SSRF : L'accès aux adresses locales, privées ou internes est strictement interdit.",
                    }
                headers = get_stealth_headers(current_url)
                headers["Accept-Encoding"] = IMAGE_FETCH_ACCEPT_ENCODING
                async with get_ssrf_safe_httpx_client(
                    timeout_seconds=IMAGE_FETCH_TIMEOUT_SEC,
                    allow_local=False,
                    filter_list=allowed_filter,
                ) as c:
                    async with c.stream("GET", current_url, headers=headers) as r:
                        if r.status_code in IMAGE_FETCH_REDIRECT_STATUS_CODES:
                            location = (r.headers.get("location") or "").strip()
                            if not location or hop >= IMAGE_FETCH_MAX_REDIRECTS:
                                return {
                                    "ok": False,
                                    "is_url": True,
                                    "error_code": "ssrf_blocked",
                                    "http_status": r.status_code,
                                    "filename": extract_url_filename(current_url),
                                    "error": "Sécurité SSRF : Redirection HTTP invalide ou limite de redirections dépassée.",
                                }
                            current_url = urljoin(current_url, location)
                            continue
                        r.raise_for_status()
                        assert_identity_encoding(r.headers.get_list("content-encoding"))
                        content_type = r.headers.get("content-type", "").lower()
                        chunks = []
                        total_read = 0
                        async for chunk in r.aiter_bytes(chunk_size=IMAGE_FETCH_CHUNK_BYTES):
                            total_read += len(chunk)
                            if total_read > max_bytes:
                                return {
                                    "ok": False,
                                    "is_url": True,
                                    "error_code": "too_large",
                                    "error": f"L'image distante dépasse la limite autorisée ({max_bytes // 1024} Ko).",
                                }
                            chunks.append(chunk)
                        raw_bytes = b"".join(chunks)
                        break

            mime = sniff_image_mime(raw_bytes, content_type=content_type, url_or_path=current_url)
            if not mime:
                return {
                    "ok": False,
                    "is_url": True,
                    "error_code": "invalid_mime",
                    "content_type": content_type,
                    "error": f"Ressource distante rejetée : type MIME détecté `{content_type or 'inconnu'}` invalide (image requise).",
                }
            if disallow_svg and mime == "image/svg+xml":
                return {
                    "ok": False,
                    "is_url": True,
                    "error_code": "svg_not_supported",
                    "error": "Le format vectoriel SVG n'est pas supporté en entrée vision raster (formats acceptés : PNG, JPEG, WEBP, GIF).",
                }
            fname = extract_url_filename(current_url, mime=mime)
            b64 = pybase64.b64encode(raw_bytes).decode("utf-8")
            return {
                "ok": True,
                "is_url": True,
                "b64": b64,
                "mime": mime,
                "filename": fname,
                "raw_bytes": raw_bytes,
                "size_bytes": len(raw_bytes),
            }
        except ValueError as e:
            return {
                "ok": False,
                "is_url": True,
                "error_code": "ssrf_blocked",
                "filename": extract_url_filename(current_url),
                "error": f"Sécurité SSRF : {str(e)}",
            }
        except httpx.HTTPStatusError as e:
            status_code = e.response.status_code
            fname = extract_url_filename(current_url)
            if status_code == 404:
                return {
                    "ok": False,
                    "is_url": True,
                    "error_code": "http_404",
                    "http_status": 404,
                    "filename": fname,
                    "error": "Ressource distante introuvable (HTTP 404).",
                }
            return {
                "ok": False,
                "is_url": True,
                "error_code": "http_status",
                "http_status": status_code,
                "filename": fname,
                "remote_fallback": True,
                "error": f"Requête serveur filtrée par l'hôte distant (HTTP {status_code}).",
            }
        except Exception as e:
            fname = extract_url_filename(current_url)
            return {
                "ok": False,
                "is_url": True,
                "error_code": "timeout_or_network",
                "filename": fname,
                "remote_fallback": True,
                "error": f"Délai ou erreur réseau lors du téléchargement de l'image distante : {str(e)}",
            }

    fpath = resolve_extended_file_path(user_id, chat_id, clean_target, workspace=workspace)
    if not fpath or not os.path.isfile(fpath):
        return {
            "ok": False,
            "is_url": False,
            "error_code": "not_found",
            "error": f"Ressource image locale `{clean_target}` introuvable dans l'Espace Personnel.",
        }
    try:
        fsize = os.path.getsize(fpath)
        if fsize > max_bytes:
            return {
                "ok": False,
                "is_url": False,
                "error_code": "too_large",
                "error": f"L'image locale dépasse la limite autorisée ({max_bytes // 1024} Ko).",
            }
        with open(fpath, "rb") as f:
            raw_bytes = f.read()
        mime = sniff_image_mime(raw_bytes, url_or_path=fpath)
        if not mime:
            return {
                "ok": False,
                "is_url": False,
                "error_code": "invalid_mime",
                "error": f"Le fichier local `{clean_target}` n'est pas une image valide.",
            }
        if disallow_svg and mime == "image/svg+xml":
            return {
                "ok": False,
                "is_url": False,
                "error_code": "svg_not_supported",
                "error": "Le format vectoriel SVG n'est pas supporté en entrée vision raster (formats acceptés : PNG, JPEG, WEBP, GIF).",
            }
        b64 = pybase64.b64encode(raw_bytes).decode("utf-8")
        fname = extract_clean_filename(fpath)
        return {
            "ok": True,
            "is_url": False,
            "b64": b64,
            "mime": mime,
            "filename": fname,
            "filepath": fpath,
            "raw_bytes": raw_bytes,
            "size_bytes": len(raw_bytes),
        }
    except Exception as e:
        return {
            "ok": False,
            "is_url": False,
            "error_code": "read_error",
            "error": f"Erreur lecture fichier image : {str(e)}",
        }
