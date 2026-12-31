# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Network Safety (Anti-SSRF)
author: Wilfried BARNAVON
version: 7.0.0.2
description: Module anti-SSRF souverain (Apache 2.0) : validation RFC 3986 stdlib, dé-encapsulation IPv6, filtrage hôte/CIDR, DNS pinning aiohttp/httpx et garde Content-Encoding.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-08b — Déclaration explicite de __all__ exposant les constantes et fonctions SSOT publiques.
# 7.0.0.1: Lot V7-04 — Création Clean Room Apache 2.0 du module anti-SSRF souverain (SD1.3 / F-D1-41) : validation RFC 3986 stdlib pure, dé-encapsulation IPv6, DNS pinning aiohttp/httpx, assert_identity_encoding, zéro requests/validators/open_webui.

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
from typing import Any, Optional, Sequence, Union
from urllib.parse import urlsplit

try:
    import aiohttp  # type: ignore[import-not-found]
except ImportError:
    aiohttp = None  # type: ignore[assignment]

try:
    import httpx  # type: ignore[import-not-found]
except ImportError:
    httpx = None  # type: ignore[assignment]

try:
    import httpcore  # type: ignore[import-not-found]
except ImportError:
    httpcore = None  # type: ignore[assignment]

SSRF_MAX_URL_LENGTH: int = 8192
SSRF_MAX_HOSTNAME_LENGTH: int = 253
SSRF_MIN_PORT: int = 1
SSRF_MAX_PORT: int = 65535
SSRF_MIN_PRINTABLE_ASCII: int = 33
SSRF_ASCII_DEL: int = 127
SSRF_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
SSRF_INTERNAL_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "host.docker.internal",
        "gateway.docker.internal",
        "ip6-localhost",
        "ip6-loopback",
    }
)
SSRF_INTERNAL_SUFFIXES: tuple[str, ...] = (".local", ".internal", ".localhost")
SSRF_INTERNAL_PREFIXES: tuple[str, ...] = ("echo-",)
SSRF_DEFAULT_TIMEOUT_SEC: float = 10.0
SSRF_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
SSRF_DEFAULT_MAX_REDIRECTS: int = 5
SSRF_IDENTITY_ENCODINGS: frozenset[str] = frozenset({"", "identity"})
SSRF_TRUTHY_ENV_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
SSRF_ENV_ALLOW_LOCAL: str = "ENABLE_LOCAL_WEB_FETCH"
SSRF_ENV_FILTER_LIST: str = "WEB_FETCH_FILTER_LIST"
SSRF_WILDCARD_PATTERN: str = "*"
SSRF_BLOCK_PREFIX: str = "!"
_IPV4_COMPAT_PREFIX: bytes = b"\x00" * 12
_NAT64_WELL_KNOWN_PREFIX: bytes = b"\x00\x64\xff\x9b" + b"\x00" * 8
_NAT64_LOCAL_PREFIX: bytes = b"\x00\x64\xff\x9b\x00\x01"
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def _default_allow_local() -> bool:
    return os.getenv(SSRF_ENV_ALLOW_LOCAL, "").strip().lower() in SSRF_TRUTHY_ENV_VALUES


def _default_filter_list() -> list[str]:
    raw = os.getenv(SSRF_ENV_FILTER_LIST, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _strip_ipv6_zone(ip_str: str) -> str:
    return ip_str.split("%", 1)[0]


def _try_parse_ip(value: str) -> Optional[IPAddress]:
    cleaned = _strip_ipv6_zone(value).strip()
    if not cleaned:
        return None
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _embedded_ipv4(addr: IPAddress) -> list[ipaddress.IPv4Address]:
    if not isinstance(addr, ipaddress.IPv6Address):
        return []
    embedded: list[ipaddress.IPv4Address] = []
    if addr.ipv4_mapped is not None:
        embedded.append(addr.ipv4_mapped)
    if addr.sixtofour is not None:
        embedded.append(addr.sixtofour)
    if addr.teredo is not None:
        embedded.extend(addr.teredo)
    raw = addr.packed
    if raw[: len(_IPV4_COMPAT_PREFIX)] == _IPV4_COMPAT_PREFIX:
        embedded.append(ipaddress.IPv4Address(raw[len(_IPV4_COMPAT_PREFIX) :]))
    if raw[: len(_NAT64_WELL_KNOWN_PREFIX)] == _NAT64_WELL_KNOWN_PREFIX:
        embedded.append(ipaddress.IPv4Address(raw[len(_NAT64_WELL_KNOWN_PREFIX) :]))
    if raw[: len(_NAT64_LOCAL_PREFIX)] == _NAT64_LOCAL_PREFIX:
        # RFC 6052 / RFC 8215 (/48) : octet 8 réservé (u).
        embedded.append(ipaddress.IPv4Address(bytes((raw[6], raw[7], raw[9], raw[10]))))
    return embedded


def _is_disallowed_ip(addr: IPAddress) -> bool:
    # Garde is_multicast explicite conservée en défense en profondeur.
    return (
        (not addr.is_global)
        or addr.is_multicast
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_unspecified
    )


def _is_internal_hostname(host: str) -> bool:
    h = host.strip().lower().rstrip(".")
    return (
        h in SSRF_INTERNAL_HOSTNAMES
        or h.startswith(SSRF_INTERNAL_PREFIXES)
        or h.endswith(SSRF_INTERNAL_SUFFIXES)
    )


def _split_allow_block_lists(filter_list: Sequence[str] | None) -> tuple[list[str], list[str]]:
    allow_list: list[str] = []
    block_list: list[str] = []
    if not filter_list:
        return allow_list, block_list
    for raw_entry in filter_list:
        entry = str(raw_entry).strip()
        if not entry:
            continue
        if entry.startswith(SSRF_BLOCK_PREFIX):
            blocked = entry[len(SSRF_BLOCK_PREFIX) :].strip()
            if blocked:
                block_list.append(blocked)
        else:
            allow_list.append(entry)
    return allow_list, block_list


def _host_matches_pattern(host: str, pattern: str) -> bool:
    h = _strip_ipv6_zone(host).strip().lower().rstrip(".")
    p = pattern.strip().lower().rstrip(".")
    if not h or not p:
        return False
    if p == SSRF_WILDCARD_PATTERN:
        return True
    try:
        network = ipaddress.ip_network(p, strict=False)
    except ValueError:
        network = None
    if network is not None:
        parsed_ip = _try_parse_ip(h)
        if parsed_ip is None:
            return False
        candidates: list[IPAddress] = [parsed_ip, *_embedded_ipv4(parsed_ip)]
        return any(candidate in network for candidate in candidates)
    if p.startswith("."):
        return h == p.lstrip(".") or h.endswith(p)
    return h == p or h.endswith("." + p)


def is_host_blocked(
    host: str | Sequence[str],
    filter_list: Sequence[str] | None = None,
) -> bool:
    hosts = [host] if isinstance(host, str) else list(host)
    eff_filter = _default_filter_list() if filter_list is None else filter_list
    _, block_list = _split_allow_block_lists(eff_filter)
    if not block_list:
        return False
    return any(_host_matches_pattern(h, pat) for h in hosts for pat in block_list)


def is_host_allowed(
    host: str | Sequence[str],
    filter_list: Sequence[str] | None = None,
) -> bool:
    hosts = [host] if isinstance(host, str) else list(host)
    eff_filter = _default_filter_list() if filter_list is None else filter_list
    if not eff_filter:
        return True
    allow_list, _ = _split_allow_block_lists(eff_filter)
    if is_host_blocked(hosts, eff_filter):
        return False
    if allow_list:
        return any(_host_matches_pattern(h, pat) for h in hosts for pat in allow_list)
    return True


def is_identity_encoding(content_encodings: Sequence[str]) -> bool:
    return all(
        tok.strip().lower() in SSRF_IDENTITY_ENCODINGS
        for hdr in content_encodings
        for tok in str(hdr).split(",")
    )


def assert_identity_encoding(content_encodings: Sequence[str]) -> None:
    if not is_identity_encoding(content_encodings):
        raise ValueError(f"Unsupported Content-Encoding: {list(content_encodings)!r}")


def _parse_and_validate_url_syntax(
    url: str,
    *,
    allow_local: bool,
    reject_userinfo: bool = True,
) -> str:
    if not isinstance(url, str):
        raise ValueError("URL must be a string.")
    if not url:
        raise ValueError("URL must not be empty.")
    if len(url) > SSRF_MAX_URL_LENGTH:
        raise ValueError(f"URL exceeds maximum length ({SSRF_MAX_URL_LENGTH}).")
    for ch in url:
        code = ord(ch)
        if ch == "\\" or code < SSRF_MIN_PRINTABLE_ASCII or code == SSRF_ASCII_DEL:
            raise ValueError("URL contains forbidden control, whitespace, or backslash character.")

    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in SSRF_ALLOWED_SCHEMES:
        raise ValueError(f"URL scheme not allowed: {parsed.scheme!r}")
    if not parsed.netloc:
        raise ValueError("URL must include a network location.")
    if reject_userinfo and (parsed.username is not None or parsed.password is not None):
        raise ValueError("URL userinfo credentials are not allowed.")

    port = parsed.port
    if port is not None and not (SSRF_MIN_PORT <= port <= SSRF_MAX_PORT):
        raise ValueError(f"URL port out of range: {port}")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("URL must include a hostname.")

    if _try_parse_ip(hostname) is not None:
        return _strip_ipv6_zone(hostname)

    bare_host = hostname.rstrip(".")
    if not bare_host:
        raise ValueError("URL hostname is empty.")
    try:
        ascii_host = bare_host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"Invalid IDNA hostname: {hostname!r}") from exc

    if not ascii_host or len(ascii_host) > SSRF_MAX_HOSTNAME_LENGTH:
        raise ValueError(f"Invalid hostname length: {ascii_host!r}")

    labels = ascii_host.split(".")
    if not all(_DNS_LABEL_RE.match(label) for label in labels):
        raise ValueError(f"Invalid DNS label in hostname: {ascii_host!r}")

    if not allow_local:
        if "." not in ascii_host:
            raise ValueError(f"Unqualified hostname is not allowed: {ascii_host!r}")
        if labels[-1].isdigit():
            raise ValueError(f"Numeric TLD or shorthand IP is not allowed: {ascii_host!r}")
        if _is_internal_hostname(ascii_host):
            raise ValueError(f"Internal hostname is not allowed: {ascii_host!r}")

    return ascii_host


def _assert_host_allowed(
    host: Optional[str],
    *,
    allow_local: bool,
    filter_list: Sequence[str],
) -> str:
    normalized = _strip_ipv6_zone(host or "").strip().lower().rstrip(".")
    if not normalized:
        raise ValueError("Host must not be empty.")
    if not allow_local and _is_internal_hostname(normalized):
        raise ValueError(f"Internal hostname is not allowed: {normalized!r}")
    if not is_host_allowed(normalized, filter_list):
        raise ValueError(f"Host is denied by filter policy: {normalized!r}")
    return normalized


def _assert_addresses_allowed(
    addresses: Sequence[str],
    *,
    allow_local: bool,
    filter_list: Sequence[str],
) -> None:
    if not addresses and not allow_local:
        raise ValueError("Hostname did not resolve to any IP address.")
    for raw_addr in addresses:
        ip = _try_parse_ip(raw_addr)
        if ip is None:
            raise ValueError(f"Invalid resolved IP address: {raw_addr!r}")
        candidates: list[IPAddress] = [ip, *_embedded_ipv4(ip)]
        if is_host_blocked([str(c) for c in candidates], filter_list):
            raise ValueError(f"Resolved IP address is blocked by filter policy: {ip}")
        if not allow_local:
            for candidate in candidates:
                if _is_disallowed_ip(candidate):
                    raise ValueError(f"Resolved IP address is not allowed: {candidate}")


def resolve_hostname(hostname: str) -> tuple[list[str], list[str]]:
    ipv4_list: list[str] = []
    ipv6_list: list[str] = []
    seen_v4: set[str] = set()
    seen_v6: set[str] = set()
    for family, _, _, _, sockaddr in socket.getaddrinfo(hostname, None):
        raw_ip = str(sockaddr[0])
        clean_ip = _strip_ipv6_zone(raw_ip)
        if family == socket.AF_INET:
            if clean_ip not in seen_v4:
                seen_v4.add(clean_ip)
                ipv4_list.append(clean_ip)
        elif family == socket.AF_INET6:
            if clean_ip not in seen_v6:
                seen_v6.add(clean_ip)
                ipv6_list.append(clean_ip)
    return ipv4_list, ipv6_list


def validate_url(
    url: str | Sequence[str],
    *,
    allow_local: Optional[bool] = None,
    filter_list: Optional[Sequence[str]] = None,
) -> bool:
    if isinstance(url, str):
        eff_allow_local = _default_allow_local() if allow_local is None else allow_local
        eff_filter_list = _default_filter_list() if filter_list is None else list(filter_list)
        hostname = _parse_and_validate_url_syntax(url, allow_local=eff_allow_local)
        _assert_host_allowed(hostname, allow_local=eff_allow_local, filter_list=eff_filter_list)
        ip_lit = _try_parse_ip(hostname)
        if ip_lit is not None:
            _assert_addresses_allowed(
                [str(ip_lit)],
                allow_local=eff_allow_local,
                filter_list=eff_filter_list,
            )
            return True
        try:
            ipv4_list, ipv6_list = resolve_hostname(hostname)
        except (socket.gaierror, UnicodeError) as exc:
            if not eff_allow_local:
                raise ValueError(f"DNS resolution failed for {hostname!r}: {exc}") from exc
            return True
        _assert_addresses_allowed(
            [*ipv4_list, *ipv6_list],
            allow_local=eff_allow_local,
            filter_list=eff_filter_list,
        )
        return True
    if isinstance(url, Sequence) and not isinstance(url, (bytes, bytearray)):
        return bool(url) and all(
            validate_url(item, allow_local=allow_local, filter_list=filter_list) for item in url
        )
    return False


async def async_validate_url(url: str | Sequence[str], **kwargs: Any) -> bool:
    return await asyncio.to_thread(validate_url, url, **kwargs)


def safe_validate_urls(urls: Sequence[str], **kwargs: Any) -> list[str]:
    valid: list[str] = []
    for item in urls:
        try:
            if validate_url(item, **kwargs):
                valid.append(item)
        except (ValueError, TypeError):
            continue
    return valid


def get_ssrf_safe_session(
    trust_env: bool = True,
    store_cookies: bool = True,
    *,
    timeout_seconds: Optional[float] = None,
    allow_local: Optional[bool] = None,
    filter_list: Optional[Sequence[str]] = None,
) -> Any:
    if aiohttp is None:
        raise RuntimeError("aiohttp is not installed.")
    eff_allow_local = _default_allow_local() if allow_local is None else allow_local
    eff_filter_list = _default_filter_list() if filter_list is None else list(filter_list)

    class _SSRFSafeConnector(aiohttp.TCPConnector):  # type: ignore[misc]
        async def _resolve_host(
            self,
            host: str,
            port: int,
            traces: Any = None,
        ) -> list[dict[str, Any]]:
            results = await super()._resolve_host(host, port, traces=traces)
            addresses = [str(entry["host"]) for entry in results if entry.get("host")]
            _assert_addresses_allowed(
                addresses,
                allow_local=eff_allow_local,
                filter_list=eff_filter_list,
            )
            return results

        async def connect(self, req: Any, traces: list[Any], timeout: Any) -> Any:
            scheme = str(getattr(req.url, "scheme", "")).lower()
            if scheme not in SSRF_ALLOWED_SCHEMES:
                raise ValueError(f"URL scheme not allowed: {scheme!r}")
            _assert_host_allowed(
                getattr(req.url, "host", None),
                allow_local=eff_allow_local,
                filter_list=eff_filter_list,
            )
            return await super().connect(req, traces, timeout)

    session_kwargs: dict[str, Any] = {
        "connector": _SSRFSafeConnector(),
        "trust_env": trust_env,
    }
    if timeout_seconds is not None:
        session_kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout_seconds)
    if not store_cookies:
        session_kwargs["cookie_jar"] = aiohttp.DummyCookieJar()
    return aiohttp.ClientSession(**session_kwargs)


def get_ssrf_safe_httpx_client(
    *,
    timeout_seconds: float = SSRF_DEFAULT_TIMEOUT_SEC,
    trust_env: bool = True,
    allow_local: Optional[bool] = None,
    filter_list: Optional[Sequence[str]] = None,
) -> Any:
    if httpx is None:
        raise RuntimeError("httpx is not installed.")
    eff_allow_local = _default_allow_local() if allow_local is None else allow_local
    eff_filter_list = _default_filter_list() if filter_list is None else list(filter_list)

    transport = httpx.AsyncHTTPTransport(trust_env=trust_env)
    pinning_active = False

    if httpcore is not None and type(getattr(transport, "_pool", None)) is httpcore.AsyncConnectionPool:
        class _SSRFSafeNetworkBackend(httpcore.AsyncNetworkBackend):  # type: ignore[misc]
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            async def connect_tcp(
                self,
                host: str,
                port: int,
                timeout: Optional[float] = None,
                local_address: Optional[str] = None,
                socket_options: Optional[Any] = None,
            ) -> Any:
                _assert_host_allowed(
                    host,
                    allow_local=eff_allow_local,
                    filter_list=eff_filter_list,
                )
                ip_lit = _try_parse_ip(host)
                if ip_lit is not None:
                    candidates = [_strip_ipv6_zone(str(ip_lit))]
                else:
                    try:
                        ipv4_list, ipv6_list = await asyncio.to_thread(resolve_hostname, host)
                    except (socket.gaierror, UnicodeError) as exc:
                        raise ValueError(f"DNS resolution failed for {host!r}: {exc}") from exc
                    candidates = [*ipv4_list, *ipv6_list]
                _assert_addresses_allowed(
                    candidates,
                    allow_local=eff_allow_local,
                    filter_list=eff_filter_list,
                )
                if not candidates:
                    raise ValueError(f"No validated IP address available for {host!r}")
                last_error: Optional[OSError] = None
                for pinned_ip in candidates:
                    try:
                        return await self._inner.connect_tcp(
                            pinned_ip,
                            port,
                            timeout=timeout,
                            local_address=local_address,
                            socket_options=socket_options,
                        )
                    except OSError as exc:
                        last_error = exc
                if last_error is not None:
                    raise last_error
                raise OSError(f"Failed to connect to {host!r}")

            async def connect_unix_socket(
                self,
                path: str,
                timeout: Optional[float] = None,
                socket_options: Optional[Any] = None,
            ) -> Any:
                if not eff_allow_local:
                    raise ValueError("Unix domain sockets are not allowed.")
                return await self._inner.connect_unix_socket(
                    path,
                    timeout=timeout,
                    socket_options=socket_options,
                )

            async def sleep(self, seconds: float) -> None:
                await self._inner.sleep(seconds)

        transport._pool._network_backend = _SSRFSafeNetworkBackend(transport._pool._network_backend)
        pinning_active = True

    async def _verify_httpx_request_ssrf(request: Any) -> None:
        raw_url = str(request.url)
        hostname = _parse_and_validate_url_syntax(raw_url, allow_local=eff_allow_local)
        _assert_host_allowed(
            hostname,
            allow_local=eff_allow_local,
            filter_list=eff_filter_list,
        )
        if not pinning_active:
            await async_validate_url(
                raw_url,
                allow_local=eff_allow_local,
                filter_list=eff_filter_list,
            )

    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout_seconds,
        follow_redirects=False,
        event_hooks={"request": [_verify_httpx_request_ssrf]},
    )


__all__ = [
    "SSRF_MAX_URL_LENGTH",
    "SSRF_ALLOWED_SCHEMES",
    "SSRF_INTERNAL_HOSTNAMES",
    "SSRF_INTERNAL_SUFFIXES",
    "SSRF_INTERNAL_PREFIXES",
    "SSRF_DEFAULT_TIMEOUT_SEC",
    "SSRF_REDIRECT_STATUS_CODES",
    "SSRF_DEFAULT_MAX_REDIRECTS",
    "SSRF_IDENTITY_ENCODINGS",
    "is_host_blocked",
    "is_host_allowed",
    "is_identity_encoding",
    "assert_identity_encoding",
    "resolve_hostname",
    "validate_url",
    "async_validate_url",
    "safe_validate_urls",
    "get_ssrf_safe_session",
    "get_ssrf_safe_httpx_client",
]
