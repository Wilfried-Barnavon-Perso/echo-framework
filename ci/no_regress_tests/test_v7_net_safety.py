# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Test Suite — Anti-SSRF V7 (SD1.3 / F-D1-41)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Suite anti-régression 100 % hermétique couvrant echo_net_safety.py et echo_http.py (Option A).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-04 — Suite anti-régression SD1.3 / F-D1-41 (echo_net_safety.py & echo_http.py Option A).

from __future__ import annotations

import ast
import asyncio
import importlib.util
import re
import socket
import sys
import unittest
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, patch

from _test_isolation import ModuleIsolationGuard, REPO_ROOT

LIBS_DIR = REPO_ROOT / "14-owui-libs"
NET_SAFETY_PATH = LIBS_DIR / "echo_net_safety.py"
ECHO_HTTP_PATH = LIBS_DIR / "echo_http.py"
AUDIT_KISS_PATH = REPO_ROOT / "ci" / "audit_kiss_ssot.py"

FORBIDDEN_IMPORTS = frozenset({"requests", "validators", "open_webui", "langchain", "aiosqlite"})
PUBLIC_IPV4 = "93.184.216.34"
MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDAT"
    b"\x08\xd7c\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd"
    b"\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)

_ISOLATION = ModuleIsolationGuard()
_SAVED_LIB_MODULES: Dict[str, Any] = {}
echo_net_safety: Any = None
echo_http: Any = None


def setUpModule() -> None:
    global echo_net_safety, echo_http
    _ISOLATION.snapshot()
    for mod_name in ("echo_net_safety", "echo_http"):
        if mod_name in sys.modules:
            _SAVED_LIB_MODULES[mod_name] = sys.modules[mod_name]
    libs_str = str(LIBS_DIR)
    if libs_str not in sys.path:
        sys.path.insert(0, libs_str)
    import echo_net_safety as _ns  # type: ignore[import-not-found]
    import echo_http as _eh  # type: ignore[import-not-found]
    echo_net_safety = _ns
    echo_http = _eh


def tearDownModule() -> None:
    for mod_name in ("echo_net_safety", "echo_http"):
        if mod_name in _SAVED_LIB_MODULES:
            sys.modules[mod_name] = _SAVED_LIB_MODULES[mod_name]
        else:
            sys.modules.pop(mod_name, None)
    _SAVED_LIB_MODULES.clear()
    _ISOLATION.restore()


def _parse_header_version_and_fifo(path: Path) -> Tuple[str, List[str]]:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^version:\s*(\S+)\s*$", text, re.MULTILINE)
    if not m:
        raise AssertionError(f"Champ version: manquant dans {path}")
    version = m.group(1)
    lines = text.splitlines()
    try:
        idx = next(i for i, line in enumerate(lines) if line.strip() == "# Historique des versions :")
    except StopIteration as exc:
        raise AssertionError(f"Bloc Historique des versions manquant dans {path}") from exc
    entries: List[str] = []
    for line in lines[idx + 1 :]:
        if re.match(r"^#\s+\d+\.\d+\.\d+\.\d+:", line):
            entries.append(line)
        else:
            break
    return version, entries


def _collect_forbidden_imports(py_path: Path) -> List[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    violations: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in FORBIDDEN_IMPORTS:
                    violations.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if mod in FORBIDDEN_IMPORTS:
                violations.append(f"from {node.module} import ...")
        elif isinstance(node, ast.Call):
            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr
            if func_name in ("__import__", "import_module") and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    root = arg0.value.split(".", 1)[0]
                    if root in FORBIDDEN_IMPORTS:
                        violations.append(f"{func_name}({arg0.value!r})")
    return violations


def _load_net_safety_lite() -> Any:
    spec = importlib.util.spec_from_file_location("echo_net_safety_lite_test", NET_SAFETY_PATH)
    if spec is None or spec.loader is None:
        raise AssertionError("Impossible de créer le ModuleSpec pour echo_net_safety.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"aiohttp": None, "httpx": None, "httpcore": None}):
        spec.loader.exec_module(module)
    return module


def _public_resolve(hostname: str) -> Tuple[List[str], List[str]]:
    return [PUBLIC_IPV4], []


class _FakeHeaders:
    def __init__(self, items: Dict[str, str | List[str]]) -> None:
        self._items: Dict[str, List[str]] = {}
        for k, v in items.items():
            if isinstance(v, list):
                self._items[k.lower()] = list(v)
            else:
                self._items[k.lower()] = [v]

    def get(self, key: str, default: str = "") -> str:
        vals = self._items.get(key.lower())
        return vals[0] if vals else default

    def get_list(self, key: str) -> List[str]:
        return list(self._items.get(key.lower(), []))


class _FakeStreamResponse:
    def __init__(
        self,
        url: str,
        status_code: int,
        headers: Optional[Dict[str, str | List[str]]] = None,
        body: bytes = b"",
    ) -> None:
        self.url = url
        self.status_code = status_code
        self.headers = _FakeHeaders(headers or {})
        self._body = body

    async def __aenter__(self) -> "_FakeStreamResponse":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx  # type: ignore[import-not-found]
            req = httpx.Request("GET", self.url)
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    async def aiter_bytes(self, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]


class _FakeHttpxClient:
    def __init__(
        self,
        handler: Callable[[str, str, Dict[str, str]], _FakeStreamResponse],
        recorded: List[Tuple[str, str, Dict[str, str]]],
    ) -> None:
        self._handler = handler
        self._recorded = recorded

    async def __aenter__(self) -> "_FakeHttpxClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def stream(self, method: str, url: str, headers: Optional[Dict[str, str]] = None) -> _FakeStreamResponse:
        hdrs = dict(headers or {})
        self._recorded.append((method, url, hdrs))
        return self._handler(method, url, hdrs)


class TestV7NetSafetyCompliance(unittest.TestCase):
    """Groupe 1 : Conformité V7 Clean Room, FIFO, AST, SSOT et conteneurs légers."""

    def test_spdx_version_and_fifo_headers(self) -> None:
        for path in (NET_SAFETY_PATH, ECHO_HTTP_PATH, AUDIT_KISS_PATH):
            text = path.read_text(encoding="utf-8")
            self.assertIn("# SPDX-License-Identifier: Apache-2.0", text, str(path))
            version, entries = _parse_header_version_and_fifo(path)
            self.assertRegex(version, r"^7\.0\.0\.\d+$", str(path))
            self.assertGreaterEqual(len(entries), 1, str(path))
            self.assertLessEqual(len(entries), 5, str(path))
            self.assertTrue(
                entries[0].startswith(f"# {version}:"),
                f"Entrée FIFO #1 incohérente dans {path}: {entries[0]!r}",
            )

    def test_ast_zero_forbidden_imports(self) -> None:
        self.assertEqual(_collect_forbidden_imports(NET_SAFETY_PATH), [])

    def test_lightweight_container_import_without_http_deps(self) -> None:
        lite = _load_net_safety_lite()
        self.assertIsNone(lite.aiohttp)
        self.assertIsNone(lite.httpx)
        self.assertIsNone(lite.httpcore)
        with patch.object(lite, "resolve_hostname", _public_resolve):
            self.assertTrue(lite.validate_url("https://example.com/ok.png", allow_local=False))
            self.assertEqual(
                lite.safe_validate_urls(
                    ["https://example.com/ok.png", "http://127.0.0.1/bad"],
                    allow_local=False,
                ),
                ["https://example.com/ok.png"],
            )
        self.assertTrue(lite.is_host_allowed("cdn.example.com", ["example.com"]))
        self.assertTrue(lite.is_host_blocked("127.0.0.1", ["!127.0.0.0/8"]))
        lite.assert_identity_encoding(["identity"])
        with self.assertRaises(RuntimeError):
            lite.get_ssrf_safe_session()
        with self.assertRaises(RuntimeError):
            lite.get_ssrf_safe_httpx_client()

    def test_ssot_named_constants_coherence(self) -> None:
        self.assertEqual(echo_net_safety.SSRF_MAX_URL_LENGTH, 8192)
        self.assertEqual(echo_net_safety.SSRF_ALLOWED_SCHEMES, frozenset({"http", "https"}))
        self.assertIn("localhost", echo_net_safety.SSRF_INTERNAL_HOSTNAMES)
        self.assertIn("host.docker.internal", echo_net_safety.SSRF_INTERNAL_HOSTNAMES)
        self.assertIn(".local", echo_net_safety.SSRF_INTERNAL_SUFFIXES)
        self.assertIn(".internal", echo_net_safety.SSRF_INTERNAL_SUFFIXES)
        self.assertIn(".localhost", echo_net_safety.SSRF_INTERNAL_SUFFIXES)
        self.assertIn("echo-", echo_net_safety.SSRF_INTERNAL_PREFIXES)
        self.assertEqual(echo_net_safety.SSRF_DEFAULT_TIMEOUT_SEC, 10.0)
        self.assertEqual(
            echo_net_safety.SSRF_REDIRECT_STATUS_CODES,
            frozenset({301, 302, 303, 307, 308}),
        )
        self.assertEqual(echo_net_safety.SSRF_DEFAULT_MAX_REDIRECTS, 5)
        self.assertEqual(echo_net_safety.SSRF_IDENTITY_ENCODINGS, frozenset({"", "identity"}))
        self.assertEqual(echo_http.IMAGE_FETCH_TIMEOUT_SEC, echo_net_safety.SSRF_DEFAULT_TIMEOUT_SEC)
        self.assertEqual(echo_http.IMAGE_FETCH_CHUNK_BYTES, 65536)
        self.assertEqual(echo_http.IMAGE_FETCH_MAX_BYTES_DEFAULT, 30 * 1024 * 1024)
        self.assertEqual(echo_http.IMAGE_FETCH_MAX_REDIRECTS, echo_net_safety.SSRF_DEFAULT_MAX_REDIRECTS)
        self.assertEqual(
            echo_http.IMAGE_FETCH_REDIRECT_STATUS_CODES,
            echo_net_safety.SSRF_REDIRECT_STATUS_CODES,
        )
        self.assertEqual(echo_http.IMAGE_FETCH_ACCEPT_ENCODING, "identity")


class TestV7NetSafetyRFC3986(unittest.TestCase):
    """Groupe 2 : Validation lexicale RFC 3986 stdlib pure."""

    def test_reject_non_str_empty_and_oversized(self) -> None:
        self.assertFalse(echo_net_safety.validate_url(None, allow_local=False))
        self.assertFalse(echo_net_safety.validate_url(123, allow_local=False))
        with self.assertRaises(ValueError):
            echo_net_safety.validate_url("", allow_local=False)
        oversized = "https://example.com/" + ("a" * echo_net_safety.SSRF_MAX_URL_LENGTH)
        with self.assertRaises(ValueError):
            echo_net_safety.validate_url(oversized, allow_local=False)

    def test_reject_forbidden_schemes_confusion_userinfo_ports_and_hosts(self) -> None:
        bad_urls = [
            "file:///etc/passwd",
            "ftp://example.com/resource",
            "gopher://127.0.0.1:6379/",
            "javascript:alert(1)",
            "http://127.0.0.1\\@1.1.1.1/",
            "https://example.com/\tpath",
            "https://example.com/\npath",
            "https://example.com/\rpath",
            "https://example.com/ path",
            "https://example.com/\x00path",
            "http://user:pass@example.com/",
            "https://example.com:0/",
            "https://example.com:70000/",
            "https://example.com:abc/",
            "http://redis:6379/",
            "http://2130706433/",
            "http://127.1/",
            "http://0177.0.0.1/",
            "http://localhost/",
            "http://localhost.localdomain/",
            "http://host.docker.internal/",
            "http://gateway.docker.internal/",
            "http://ip6-localhost/",
            "http://ip6-loopback/",
            "http://echo-qdrant/",
            "http://api.local/",
            "http://svc.internal/",
            "http://sub.localhost/",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    echo_net_safety.validate_url(url, allow_local=False)

    def test_accept_valid_public_urls(self) -> None:
        with patch.object(echo_net_safety, "resolve_hostname", _public_resolve):
            self.assertTrue(echo_net_safety.validate_url("https://example.com/img.png", allow_local=False))
            self.assertTrue(echo_net_safety.validate_url("http://93.184.216.34/a.png", allow_local=False))
            self.assertTrue(
                echo_net_safety.validate_url(
                    "https://[2606:2800:220:1:248:1893:25c8:1946]/a.png",
                    allow_local=False,
                )
            )


class TestV7NetSafetyIPAndEncapsulation(unittest.TestCase):
    """Groupe 3 : Blocage IPv4, IPv6, Multicast et IPv6 encapsulées."""

    def test_block_disallowed_ipv4_ipv6_and_multicast(self) -> None:
        blocked_urls = [
            "http://127.0.0.1/",
            "http://10.0.0.1/",
            "http://172.16.0.1/",
            "http://192.168.1.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/",
            "http://0.0.0.0/",
            "http://224.0.0.1/",
            "http://240.0.0.1/",
            "http://[::1]/",
            "http://[::]/",
            "http://[fc00::1]/",
            "http://[fd12::1]/",
            "http://[fe80::1]/",
            "http://[fe80::1%eth0]/",
            "http://[fe80::1%25eth0]/",
            "http://[ff02::1]/",
        ]
        for url in blocked_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    echo_net_safety.validate_url(url, allow_local=False)

    def test_block_embedded_ipv6_addresses(self) -> None:
        embedded_urls = [
            "http://[::ffff:127.0.0.1]/",
            "http://[::ffff:169.254.169.254]/",
            "http://[2002:7f00:0001::]/",
            "http://[2001:0000:4136:e378:0000:0000:80ff:fffe]/",
            "http://[::127.0.0.1]/",
            "http://[64:ff9b::10.0.0.1]/",
            "http://[64:ff9b:1:0a00:0001::]/",
        ]
        for url in embedded_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    echo_net_safety.validate_url(url, allow_local=False)

    def test_dns_gaierror_behavior(self) -> None:
        with patch.object(echo_net_safety, "resolve_hostname", side_effect=socket.gaierror("NXDOMAIN")):
            with self.assertRaises(ValueError):
                echo_net_safety.validate_url("https://nonexistent.example.com/", allow_local=False)
            self.assertTrue(echo_net_safety.validate_url("https://nonexistent.example.com/", allow_local=True))


class TestV7NetSafetyFiltering(unittest.TestCase):
    """Groupe 4 : Filtrage is_host_allowed / is_host_blocked et safe_validate_urls."""

    def test_allow_block_priority_and_dns_boundaries(self) -> None:
        flt = ["example.com", "!blocked.example.com"]
        self.assertTrue(echo_net_safety.is_host_allowed("example.com", flt))
        self.assertTrue(echo_net_safety.is_host_allowed("cdn.example.com", flt))
        self.assertFalse(echo_net_safety.is_host_allowed("evil-example.com", flt))
        self.assertFalse(echo_net_safety.is_host_allowed("blocked.example.com", flt))
        self.assertTrue(echo_net_safety.is_host_blocked("blocked.example.com", flt))

        with patch.object(echo_net_safety, "resolve_hostname", _public_resolve):
            with self.assertRaises(ValueError):
                echo_net_safety.validate_url(
                    "https://evil.org/example.com",
                    allow_local=False,
                    filter_list=["example.com"],
                )

    def test_cidr_and_embedded_ipv4_block(self) -> None:
        flt = ["!10.0.0.0/8", "!2001:db8::/32"]
        self.assertTrue(echo_net_safety.is_host_blocked("10.1.2.3", flt))
        self.assertTrue(echo_net_safety.is_host_blocked("::ffff:10.0.0.1", flt))
        self.assertTrue(echo_net_safety.is_host_blocked("2001:db8::1", flt))
        self.assertFalse(echo_net_safety.is_host_blocked("93.184.216.34", flt))

    def test_safe_validate_urls(self) -> None:
        with patch.object(echo_net_safety, "resolve_hostname", _public_resolve):
            result = echo_net_safety.safe_validate_urls(
                [
                    "https://example.com/a.png",
                    "http://127.0.0.1/b.png",
                    "ftp://example.com/c.png",
                    "http://93.184.216.34/d.png",
                ],
                allow_local=False,
            )
        self.assertEqual(result, ["https://example.com/a.png", "http://93.184.216.34/d.png"])


class TestV7NetSafetyEncoding(unittest.TestCase):
    """Groupe 5 : Anti-Compression Bomb (Content-Encoding identity strict)."""

    def test_identity_encodings_accepted(self) -> None:
        for values in ([], [""], ["identity"], ["IDENTITY, identity"]):
            with self.subTest(values=values):
                self.assertTrue(echo_net_safety.is_identity_encoding(values))
                echo_net_safety.assert_identity_encoding(values)

    def test_compressed_encodings_rejected(self) -> None:
        for values in (["gzip"], ["br"], ["deflate"], ["identity, gzip"]):
            with self.subTest(values=values):
                self.assertFalse(echo_net_safety.is_identity_encoding(values))
                with self.assertRaises(ValueError):
                    echo_net_safety.assert_identity_encoding(values)


class TestV7NetSafetyDNSPinning(unittest.TestCase):
    """Groupe 6 : DNS Rebinding Pinning (aiohttp & httpx)."""

    def test_aiohttp_connector_blocks_private_resolution_and_connect(self) -> None:
        if echo_net_safety.aiohttp is None:
            self.skipTest("aiohttp non installé dans cet environnement.")

        async def _run() -> None:
            async with echo_net_safety.get_ssrf_safe_session(allow_local=False) as session:
                connector = session.connector
                assert connector is not None
                for bad_ip in ("127.0.0.1", "169.254.169.254"):
                    with patch.object(
                        echo_net_safety.aiohttp.TCPConnector,
                        "_resolve_host",
                        new=AsyncMock(return_value=[{"host": bad_ip}]),
                    ):
                        with self.assertRaises(ValueError):
                            await connector._resolve_host("rebind.example.com", 443)

                class _FakeUrl:
                    def __init__(self, scheme: str, host: str) -> None:
                        self.scheme = scheme
                        self.host = host

                class _FakeReq:
                    def __init__(self, scheme: str, host: str) -> None:
                        self.url = _FakeUrl(scheme, host)

                with self.assertRaises(ValueError):
                    await connector.connect(_FakeReq("http", "localhost"), [], None)
                with self.assertRaises(ValueError):
                    await connector.connect(_FakeReq("file", "example.com"), [], None)

        asyncio.run(_run())

    def test_httpx_dns_rebinding_pinning_and_unix_socket_block(self) -> None:
        if echo_net_safety.httpx is None or echo_net_safety.httpcore is None:
            self.skipTest("httpx/httpcore non installés dans cet environnement.")

        async def _run() -> None:
            async with echo_net_safety.get_ssrf_safe_httpx_client(allow_local=False) as client:
                self.assertFalse(client.follow_redirects)
                backend = client._transport._pool._network_backend
                fake_inner = AsyncMock()
                fake_inner.connect_tcp = AsyncMock(return_value=object())
                original_inner = backend._inner
                backend._inner = fake_inner
                try:
                    # 1re résolution publique (validate_url OK)
                    with patch.object(
                        echo_net_safety,
                        "resolve_hostname",
                        return_value=([PUBLIC_IPV4], []),
                    ):
                        self.assertTrue(
                            echo_net_safety.validate_url(
                                "https://rebind.example.com/img.png",
                                allow_local=False,
                            )
                        )
                    # 2e résolution au moment de connect_tcp -> loopback (rebind bloqué)
                    with patch.object(
                        echo_net_safety,
                        "resolve_hostname",
                        return_value=(["127.0.0.1"], []),
                    ):
                        with self.assertRaises(ValueError):
                            await backend.connect_tcp("rebind.example.com", 443)
                    fake_inner.connect_tcp.assert_not_awaited()

                    # Preuve de pinning TCP sur IP résolue (jamais le hostname brut)
                    with patch.object(
                        echo_net_safety,
                        "resolve_hostname",
                        return_value=([PUBLIC_IPV4], []),
                    ):
                        await backend.connect_tcp("example.com", 443)
                    fake_inner.connect_tcp.assert_awaited_once()
                    pinned_host = fake_inner.connect_tcp.await_args.args[0]
                    self.assertEqual(pinned_host, PUBLIC_IPV4)
                    self.assertNotEqual(pinned_host, "example.com")

                    # Blocage Unix domain socket
                    with self.assertRaises(ValueError):
                        await backend.connect_unix_socket("/var/run/docker.sock")
                finally:
                    backend._inner = original_inner

        asyncio.run(_run())


class TestV7EchoHttpIntegration(unittest.TestCase):
    """Groupe 7 : Intégration echo_http.py (Option A & pools internes)."""

    def test_is_safe_public_url_hardened_and_domain_filter(self) -> None:
        async def _run() -> None:
            for bad in (
                "http://127.0.0.1\\@1.1.1.1/",
                "http://[::ffff:127.0.0.1]/",
                "http://[64:ff9b::10.0.0.1]/",
                "http://100.64.0.1/",
                "http://224.0.0.1/",
            ):
                self.assertFalse(await echo_http.is_safe_public_url(bad), bad)

            with patch.object(echo_net_safety, "resolve_hostname", _public_resolve):
                with patch.object(echo_http, "ECHO_ALLOWED_DOMAINS", "*"):
                    self.assertTrue(await echo_http.is_safe_public_url("https://example.com/a.png"))
                with patch.object(echo_http, "ECHO_ALLOWED_DOMAINS", "cdn.example.com"):
                    self.assertTrue(await echo_http.is_safe_public_url("https://cdn.example.com/a.png"))
                    self.assertFalse(await echo_http.is_safe_public_url("https://other.org/a.png"))

        asyncio.run(_run())

    def test_load_image_redirects_public_and_relative(self) -> None:
        async def _run() -> None:
            recorded: List[Tuple[str, str, Dict[str, str]]] = []
            routes = {
                "https://example.com/start.png": _FakeStreamResponse(
                    "https://example.com/start.png",
                    302,
                    {"Location": "https://cdn.example.com/final.png"},
                ),
                "https://cdn.example.com/final.png": _FakeStreamResponse(
                    "https://cdn.example.com/final.png",
                    200,
                    {"Content-Type": "image/png", "Content-Encoding": "identity"},
                    MINIMAL_PNG,
                ),
                "https://example.com/rel.png": _FakeStreamResponse(
                    "https://example.com/rel.png",
                    302,
                    {"Location": "/cdn/img.png"},
                ),
                "https://example.com/cdn/img.png": _FakeStreamResponse(
                    "https://example.com/cdn/img.png",
                    200,
                    {"Content-Type": "image/png"},
                    MINIMAL_PNG,
                ),
            }

            def _factory(**kwargs: Any) -> _FakeHttpxClient:
                self.assertFalse(kwargs.get("allow_local", True))
                return _FakeHttpxClient(lambda m, u, h: routes[u], recorded)

            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(echo_http, "get_ssrf_safe_httpx_client", side_effect=_factory),
            ):
                res_abs = await echo_http.load_image_as_base64("https://example.com/start.png", "u1")
                self.assertTrue(res_abs["ok"])
                self.assertEqual(res_abs["mime"], "image/png")
                for _, _, hdrs in recorded:
                    self.assertEqual(hdrs.get("Accept-Encoding"), "identity")

                recorded.clear()
                res_rel = await echo_http.load_image_as_base64("https://example.com/rel.png", "u1")
                self.assertTrue(res_rel["ok"])
                self.assertEqual(res_rel["mime"], "image/png")
                self.assertEqual(
                    [u for _, u, _ in recorded],
                    ["https://example.com/rel.png", "https://example.com/cdn/img.png"],
                )

        asyncio.run(_run())

    def test_load_image_blocks_ssrf_redirects_loops_empty_gzip_and_rebind(self) -> None:
        async def _run() -> None:
            for target in (
                "http://127.0.0.1/secret",
                "http://169.254.169.254/latest/meta-data/",
                "http://[::ffff:127.0.0.1]/admin",
            ):
                recorded: List[Tuple[str, str, Dict[str, str]]] = []
                with (
                    patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                    patch.object(
                        echo_http,
                        "get_ssrf_safe_httpx_client",
                        side_effect=lambda **kw: _FakeHttpxClient(
                            lambda m, u, h, t=target: _FakeStreamResponse(u, 302, {"Location": t}),
                            recorded,
                        ),
                    ),
                ):
                    res = await echo_http.load_image_as_base64("https://example.com/redir.png", "u1")
                self.assertFalse(res["ok"], target)
                self.assertEqual(res["error_code"], "ssrf_blocked", target)
                self.assertNotIn("remote_fallback", res, target)

            # Boucle > IMAGE_FETCH_MAX_REDIRECTS
            recorded_loop: List[Tuple[str, str, Dict[str, str]]] = []
            counter = {"n": 0}

            def _loop_handler(m: str, u: str, h: Dict[str, str]) -> _FakeStreamResponse:
                counter["n"] += 1
                return _FakeStreamResponse(u, 302, {"Location": f"https://example.com/hop-{counter['n']}.png"})

            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(
                    echo_http,
                    "get_ssrf_safe_httpx_client",
                    side_effect=lambda **kw: _FakeHttpxClient(_loop_handler, recorded_loop),
                ),
            ):
                res_loop = await echo_http.load_image_as_base64("https://example.com/hop-0.png", "u1")
            self.assertFalse(res_loop["ok"])
            self.assertEqual(res_loop["error_code"], "ssrf_blocked")
            self.assertNotIn("remote_fallback", res_loop)
            self.assertEqual(len(recorded_loop), echo_http.IMAGE_FETCH_MAX_REDIRECTS + 1)

            # Location vide
            recorded_empty: List[Tuple[str, str, Dict[str, str]]] = []
            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(
                    echo_http,
                    "get_ssrf_safe_httpx_client",
                    side_effect=lambda **kw: _FakeHttpxClient(
                        lambda m, u, h: _FakeStreamResponse(u, 302, {"Location": ""}),
                        recorded_empty,
                    ),
                ),
            ):
                res_empty = await echo_http.load_image_as_base64("https://example.com/empty.png", "u1")
            self.assertFalse(res_empty["ok"])
            self.assertEqual(res_empty["error_code"], "ssrf_blocked")
            self.assertNotIn("remote_fallback", res_empty)

            # Content-Encoding: gzip rejeté + Accept-Encoding: identity envoyé
            recorded_gz: List[Tuple[str, str, Dict[str, str]]] = []
            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(
                    echo_http,
                    "get_ssrf_safe_httpx_client",
                    side_effect=lambda **kw: _FakeHttpxClient(
                        lambda m, u, h: _FakeStreamResponse(
                            u,
                            200,
                            {"Content-Type": "image/png", "Content-Encoding": "gzip"},
                            MINIMAL_PNG,
                        ),
                        recorded_gz,
                    ),
                ),
            ):
                res_gz = await echo_http.load_image_as_base64("https://example.com/gz.png", "u1")
            self.assertFalse(res_gz["ok"])
            self.assertEqual(res_gz["error_code"], "ssrf_blocked")
            self.assertNotIn("remote_fallback", res_gz)
            self.assertEqual(recorded_gz[0][2].get("Accept-Encoding"), "identity")

            # DNS rebinding (ValueError levée par le client SSRF-safe)
            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(
                    echo_http,
                    "get_ssrf_safe_httpx_client",
                    side_effect=ValueError("DNS rebinding detected: 127.0.0.1"),
                ),
            ):
                res_rebind = await echo_http.load_image_as_base64("https://example.com/rebind.png", "u1")
            self.assertFalse(res_rebind["ok"])
            self.assertEqual(res_rebind["error_code"], "ssrf_blocked")
            self.assertNotIn("remote_fallback", res_rebind)

        asyncio.run(_run())

    def test_load_image_remote_fallback_regression(self) -> None:
        import httpx  # type: ignore[import-not-found]

        async def _run() -> None:
            recorded_403: List[Tuple[str, str, Dict[str, str]]] = []
            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(
                    echo_http,
                    "get_ssrf_safe_httpx_client",
                    side_effect=lambda **kw: _FakeHttpxClient(
                        lambda m, u, h: _FakeStreamResponse(u, 403, {}),
                        recorded_403,
                    ),
                ),
            ):
                res_403 = await echo_http.load_image_as_base64("https://example.com/forbidden.png", "u1")
            self.assertFalse(res_403["ok"])
            self.assertEqual(res_403["error_code"], "http_status")
            self.assertTrue(res_403.get("remote_fallback"))

            with (
                patch.object(echo_net_safety, "resolve_hostname", _public_resolve),
                patch.object(
                    echo_http,
                    "get_ssrf_safe_httpx_client",
                    side_effect=httpx.ConnectTimeout("timeout"),
                ),
            ):
                res_to = await echo_http.load_image_as_base64("https://example.com/slow.png", "u1")
            self.assertFalse(res_to["ok"])
            self.assertEqual(res_to["error_code"], "timeout_or_network")
            self.assertTrue(res_to.get("remote_fallback"))

        asyncio.run(_run())

    def test_internal_pools_follow_redirects_false(self) -> None:
        async def _run() -> None:
            global_client = await echo_http._get_global_client()
            internal_client = echo_http.get_internal_http_client()
            try:
                self.assertFalse(global_client.follow_redirects)
                self.assertFalse(internal_client.follow_redirects)
            finally:
                await global_client.aclose()
                await internal_client.aclose()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
