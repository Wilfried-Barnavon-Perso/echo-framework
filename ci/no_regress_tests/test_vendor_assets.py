# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires et d'intégration pour ECHO Vendor Assets (SSOT, miroir local, routeurs & portails)."""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_assets  # noqa: E402
import echo_ui  # noqa: E402
from echo_visuals import VisualEngine  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeHttpResponse:
    """Réponse HTTP minimaliste compatible avec urllib.request.urlopen."""

    def __init__(self, payload: bytes, status: int = 200) -> None:
        self._buf = io.BytesIO(payload)
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _populate_dummy_mirror(base_dir: Path, skip_relpaths: set[str] | None = None) -> None:
    skip = skip_relpaths or set()
    for relpath in echo_assets._ALLOWED_FILES_BY_RELPATH:
        if relpath in skip:
            continue
        dest = base_dir.joinpath(*relpath.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(f"/* dummy {relpath} */\n".encode("utf-8"))


class TestVendorAssetsCatalogAndWhitelist(unittest.TestCase):
    """Axe 1 : Catalogue SSOT & contrôle strict anti-path-traversal."""

    def test_catalog_counts_versions_and_media_types(self) -> None:
        self.assertEqual(len(echo_assets.ECHO_VENDOR_ASSETS), 20)
        self.assertEqual(len(echo_assets._ALLOWED_FILES_BY_RELPATH), 22)

        seen_relpaths: set[str] = set()
        valid_media_types = {
            "application/javascript",
            "text/css",
            "font/woff2",
            "font/woff",
        }

        for key, spec in echo_assets.ECHO_VENDOR_ASSETS.items():
            self.assertEqual(spec.key, key)
            self.assertIn(spec.kind, ("js", "css", "font"))
            self.assertRegex(spec.version, r"^\d+\.\d+\.\d+$")
            files = (spec.primary,) + spec.sub_assets
            for fspec in files:
                self.assertNotIn(fspec.relpath, seen_relpaths)
                seen_relpaths.add(fspec.relpath)
                self.assertIn(spec.version, fspec.cdn_url)
                self.assertTrue(fspec.cdn_url.startswith("https://"))
                self.assertIn(fspec.media_type, valid_media_types)
                self.assertEqual(
                    echo_assets.guess_media_type(fspec.relpath),
                    fspec.media_type,
                )

    def test_resolve_allowed_relpath_rejects_traversal_and_unknown(self) -> None:
        valid = echo_assets.resolve_allowed_relpath(
            "html-to-image/1.11.11/html-to-image.js"
        )
        self.assertIsNotNone(valid)

        invalid_inputs = (
            "",
            "../etc/passwd",
            "..\\x",
            "/html-to-image/1.11.11/html-to-image.js",
            "chemin/inconnu.js",
            "html-to-image/1.11.11/\x00html-to-image.js",
            "html-to-image/./1.11.11/html-to-image.js",
        )
        for bad in invalid_inputs:
            self.assertIsNone(echo_assets.resolve_allowed_relpath(bad), msg=bad)
        self.assertIsNone(echo_assets.resolve_allowed_relpath(None))  # type: ignore[arg-type]


class TestVendorAssetsSyncAndPrune(unittest.TestCase):
    """Axe 2 : Synchronisation atomique, purge d'orphelins & cooldown d'échec."""

    def setUp(self) -> None:
        echo_assets._FAILED_AT.clear()

    def tearDown(self) -> None:
        echo_assets._FAILED_AT.clear()

    def test_sync_downloads_skips_and_prunes_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orphan = root / "mermaid" / "11.0.0" / "mermaid.min.js"
            orphan.parent.mkdir(parents=True, exist_ok=True)
            orphan.write_bytes(b"old")

            with mock.patch(
                "echo_assets.urllib.request.urlopen",
                side_effect=lambda url, timeout=15.0: _FakeHttpResponse(
                    f"/* {url} */".encode("utf-8")
                ),
            ) as mocked_open:
                res1 = echo_assets.sync_vendor_assets(base_dir=root, prune=True)
                self.assertEqual(res1["total"], 22)
                self.assertEqual(res1["downloaded"], 22)
                self.assertEqual(res1["skipped"], 0)
                self.assertEqual(res1["failed"], [])
                self.assertEqual(res1["pruned"], ["mermaid/11.0.0/mermaid.min.js"])
                self.assertFalse(orphan.exists())
                self.assertFalse((root / "mermaid" / "11.0.0").exists())
                self.assertEqual(mocked_open.call_count, 22)

                part_files = list(root.rglob("*.part"))
                self.assertEqual(part_files, [])

                res2 = echo_assets.sync_vendor_assets(base_dir=root, prune=True)
                self.assertEqual(res2["downloaded"], 0)
                self.assertEqual(res2["skipped"], 22)
                self.assertEqual(mocked_open.call_count, 22)

    def test_invalid_downloads_fail_cleanly_and_trigger_cooldown(self) -> None:
        relpath = "mermaid/11.17.2/mermaid.min.js"

        # 1. Payload vide
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            echo_assets._FAILED_AT.clear()
            with mock.patch(
                "echo_assets.urllib.request.urlopen",
                return_value=_FakeHttpResponse(b""),
            ) as mocked_open:
                with self.assertLogs("echo.assets", level="WARNING"):
                    res = echo_assets.ensure_asset_file(relpath, base_dir=root)
                self.assertIsNone(res)
                self.assertIsNone(echo_assets.get_local_file_path(relpath, base_dir=root))
                self.assertEqual(mocked_open.call_count, 1)

                # Cooldown actif : pas de nouvel appel réseau si force=False
                res_cached = echo_assets.ensure_asset_file(relpath, base_dir=root, force=False)
                self.assertIsNone(res_cached)
                self.assertEqual(mocked_open.call_count, 1)

        # 2. Dépassement taille maximale
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            echo_assets._FAILED_AT.clear()
            with mock.patch.object(echo_assets, "ECHO_ASSETS_MAX_FILE_BYTES", 8):
                with mock.patch(
                    "echo_assets.urllib.request.urlopen",
                    return_value=_FakeHttpResponse(b"0123456789"),
                ):
                    with self.assertLogs("echo.assets", level="WARNING"):
                        res = echo_assets.ensure_asset_file(relpath, base_dir=root)
                    self.assertIsNone(res)
                    self.assertEqual(list(root.rglob("*.part")), [])

        # 3. Erreur réseau URLError
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            echo_assets._FAILED_AT.clear()
            with mock.patch(
                "echo_assets.urllib.request.urlopen",
                side_effect=urllib.error.URLError("network down"),
            ):
                with self.assertLogs("echo.assets", level="WARNING"):
                    res = echo_assets.ensure_asset_file(relpath, base_dir=root)
                self.assertIsNone(res)

        # 4. SHA-256 invalide
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            echo_assets._FAILED_AT.clear()
            orig_spec = echo_assets._ALLOWED_FILES_BY_RELPATH[relpath]
            bad_spec = echo_assets.AssetFileSpec(
                relpath=orig_spec.relpath,
                cdn_url=orig_spec.cdn_url,
                media_type=orig_spec.media_type,
                sha256="0" * 64,
            )
            with mock.patch.dict(
                echo_assets._ALLOWED_FILES_BY_RELPATH, {relpath: bad_spec}
            ):
                with mock.patch(
                    "echo_assets.urllib.request.urlopen",
                    return_value=_FakeHttpResponse(b"valid-bytes"),
                ):
                    with self.assertLogs("echo.assets", level="WARNING"):
                        res = echo_assets.ensure_asset_file(relpath, base_dir=root)
                    self.assertIsNone(res)
                    self.assertIsNone(echo_assets.get_local_file_path(relpath, base_dir=root))


class TestVendorAssetsModesAndRendering(unittest.TestCase):
    """Axes 3 & 4 : Modes de résolution, sous-assets Bootstrap Icons et police Inter."""

    def test_local_first_local_and_cdn_fallback_logging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate_dummy_mirror(root)

            url_local = echo_assets.resolve_asset_url(
                "mermaid", mode="local_first", base_dir=root
            )
            self.assertEqual(
                url_local,
                "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/mermaid/11.17.2/mermaid.min.js",
            )

            # Suppression du fichier -> bascule CDN + WARNING
            (root / "mermaid" / "11.17.2" / "mermaid.min.js").unlink()
            with self.assertLogs("echo.assets", level="WARNING") as cm:
                url_cdn = echo_assets.resolve_asset_url(
                    "mermaid", mode="local_first", base_dir=root
                )
            self.assertEqual(
                url_cdn,
                "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js",
            )
            self.assertTrue(any("Fallback CDN" in msg for msg in cm.output))

    def test_bootstrap_icons_requires_sub_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate_dummy_mirror(
                root,
                skip_relpaths={"bootstrap-icons/1.10.5/font/fonts/bootstrap-icons.woff2"},
            )
            self.assertFalse(echo_assets.is_asset_available("bootstrap_icons_css", base_dir=root))
            with self.assertLogs("echo.assets", level="WARNING"):
                url = echo_assets.resolve_asset_url(
                    "bootstrap_icons_css", mode="local_first", base_dir=root
                )
            self.assertEqual(
                url,
                "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.10.5/font/bootstrap-icons.css",
            )

            woff2 = root / "bootstrap-icons" / "1.10.5" / "font" / "fonts" / "bootstrap-icons.woff2"
            woff2.write_bytes(b"woff2-dummy")
            self.assertTrue(echo_assets.is_asset_available("bootstrap_icons_css", base_dir=root))
            url_local = echo_assets.resolve_asset_url(
                "bootstrap_icons_css",
                local_prefix="/vendor-assets",
                mode="local_first",
                base_dir=root,
            )
            self.assertEqual(
                url_local,
                "/vendor-assets/bootstrap-icons/1.10.5/font/bootstrap-icons.css",
            )

    def test_cdn_fallback_local_only_and_cdn_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            css_html, js_html = echo_assets.render_asset_tags(
                ["maplibre_css", "jquery", "3dmol"],
                mode="cdn_fallback",
                base_dir=root,
            )
            self.assertIn('<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.css"', css_html)
            self.assertIn("onerror=", css_html)
            self.assertIn("console.warn", css_html)
            self.assertIn("__ECHO_ASSETS_ORIGIN__/echo/v1/assets/maplibre-gl/4.7.1/maplibre-gl.css", css_html)

            self.assertIn("<script>", js_html)
            self.assertIn("window.__ECHO_VENDOR_READY__=false", js_html)
            self.assertIn("window.__echoOnVendorReady=function", js_html)
            self.assertIn("console.warn", js_html)
            idx_jq = js_html.index("jquery/3.7.1/jquery.min.js")
            idx_3dmol = js_html.index("3dmol/2.4.2/3Dmol-min.js")
            self.assertLess(idx_jq, idx_3dmol)

            # local_only quand absent -> warning + URL locale
            with self.assertLogs("echo.assets", level="WARNING"):
                local_only_url = echo_assets.resolve_asset_url(
                    "plotly", mode="local_only", base_dir=root
                )
            self.assertEqual(
                local_only_url,
                "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/plotly/2.33.0/plotly-2.33.0.min.js",
            )

            # cdn_only même quand fichier local présent
            _populate_dummy_mirror(root)
            cdn_only_url = echo_assets.resolve_asset_url(
                "plotly", mode="cdn_only", base_dir=root
            )
            self.assertEqual(cdn_only_url, "https://cdn.plot.ly/plotly-2.33.0.min.js")

    def test_render_inter_font_css_local_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate_dummy_mirror(root)

            css_local = echo_assets.render_inter_font_css(
                local_prefix="/vendor-assets",
                mode="local_first",
                base_dir=root,
            )
            self.assertEqual(css_local.count("@font-face"), 4)
            for weight in ("300", "400", "500", "600"):
                self.assertIn(
                    f"/vendor-assets/fontsource-inter/5.0.16/inter-latin-{weight}-normal.woff2",
                    css_local,
                )

            (root / "fontsource-inter" / "5.0.16" / "inter-latin-500-normal.woff2").unlink()
            with self.assertLogs("echo.assets", level="WARNING"):
                css_fallback = echo_assets.render_inter_font_css(
                    local_prefix="/vendor-assets",
                    mode="local_first",
                    base_dir=root,
                )
            self.assertEqual(
                css_fallback,
                "@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600&display=swap');",
            )

            css_cdn_fb = echo_assets.render_inter_font_css(
                local_prefix="/vendor-assets",
                mode="cdn_fallback",
                base_dir=root,
            )
            self.assertEqual(css_cdn_fb.count("@font-face"), 4)
            for weight in ("300", "400", "500", "600"):
                self.assertIn(
                    f"/vendor-assets/fontsource-inter/5.0.16/inter-latin-{weight}-normal.woff2",
                    css_cdn_fb,
                )
            self.assertIn("cdn.jsdelivr.net/npm/@fontsource/inter@5.0.16", css_cdn_fb)


class TestVisualEngineAndEchoUIIntegration(unittest.TestCase):
    """Axe 5 : Intégration VisualEngine, EchoUI et CSP du moteur html."""

    def test_visual_engine_and_echo_ui_emit_local_urls_when_mirrored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate_dummy_mirror(root)

            with mock.patch.dict(
                os.environ,
                {
                    "ECHO_VENDOR_ASSETS_DIR": str(root),
                    "ECHO_ASSETS_MODE": "local_first",
                },
            ):
                cfg_mermaid = VisualEngine.get_config("mermaid", "Z3JhcGggVEQ7IEE-->Qjs=")
                self.assertEqual(cfg_mermaid["asset_keys"], ["mermaid"])
                self.assertEqual(
                    cfg_mermaid["scripts"],
                    ["__ECHO_ASSETS_ORIGIN__/echo/v1/assets/mermaid/11.17.2/mermaid.min.js"],
                )

                resp = echo_ui.EchoUI.build_rich_view_html("mermaid", "graph TD; A-->B;")
                html_doc = resp.body.decode("utf-8") if hasattr(resp, "body") else str(resp)
                self.assertIn(
                    "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/mermaid/11.17.2/mermaid.min.js",
                    html_doc,
                )
                self.assertIn(
                    "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/html-to-image/1.11.11/html-to-image.js",
                    html_doc,
                )

                cfg_html = VisualEngine.get_config("html", "PGRpdj5va3</")
                self.assertEqual(cfg_html["scripts"], [])
                self.assertIn(
                    "https://cdn.jsdelivr.net/npm/html-to-image@1.11.11/dist/html-to-image.js",
                    cfg_html["csp"],
                )
                self.assertIn(
                    "__ECHO_ASSETS_ORIGIN__/echo/v1/assets/html-to-image/1.11.11/html-to-image.js",
                    cfg_html["csp"],
                )


class TestAssetsFastAPIRouter(unittest.TestCase):
    """Axe 6 : Routeur FastAPI /echo/v1/assets (200 local, lazy pull, 302 CDN, 404)."""

    def setUp(self) -> None:
        echo_assets._FAILED_AT.clear()

    def tearDown(self) -> None:
        echo_assets._FAILED_AT.clear()

    def _build_client(self) -> TestClient:
        router_path = (
            REPO_ROOT
            / "16-docker-echo-webui"
            / "backend"
            / "echo_server"
            / "echo"
            / "routers"
            / "assets.py"
        )
        pkg_es = types.ModuleType("echo_server")
        pkg_es.__path__ = []  # type: ignore[attr-defined]
        pkg_echo = types.ModuleType("echo_server.echo")
        pkg_echo.__path__ = []  # type: ignore[attr-defined]
        mod_runtime = types.ModuleType("echo_server.echo.runtime")
        mod_runtime.ensure_echo_sys_path = lambda: None

        with mock.patch.dict(
            sys.modules,
            {
                "echo_server": pkg_es,
                "echo_server.echo": pkg_echo,
                "echo_server.echo.runtime": mod_runtime,
            },
        ):
            spec = importlib.util.spec_from_file_location("echo_test_assets_router", router_path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

        app = FastAPI()
        app.include_router(mod.router, prefix="/echo/v1/assets")
        return TestClient(app)

    def test_router_serves_local_lazy_pull_302_and_404(self) -> None:
        client = self._build_client()
        relpath = "mermaid/11.17.2/mermaid.min.js"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.dict(os.environ, {"ECHO_VENDOR_ASSETS_DIR": str(root)}):
                # 1. 404 chemin inconnu & traversal URL-encodé
                r_unknown = client.get("/echo/v1/assets/chemin/inconnu.js")
                self.assertEqual(r_unknown.status_code, 404)

                r_trav = client.get("/echo/v1/assets/%2e%2e/%2e%2e/etc/passwd")
                self.assertEqual(r_trav.status_code, 404)

                # 2. Présent localement -> 200 + headers immuables
                dest = root.joinpath(*relpath.split("/"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"console.log('mermaid');")

                r_local = client.get(f"/echo/v1/assets/{relpath}")
                self.assertEqual(r_local.status_code, 200)
                self.assertEqual(
                    r_local.headers.get("cache-control"),
                    "public, max-age=31536000, immutable",
                )
                self.assertEqual(r_local.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(r_local.headers.get("access-control-allow-origin"), "*")
                self.assertEqual(r_local.content, b"console.log('mermaid');")

                r_head = client.head(f"/echo/v1/assets/{relpath}")
                self.assertEqual(r_head.status_code, 200)
                self.assertEqual(r_head.headers.get("access-control-allow-origin"), "*")

                # 3. Absent localement + pull lazy réussi -> 200 & écrit sur disque
                dest.unlink()
                with mock.patch(
                    "echo_assets.urllib.request.urlopen",
                    return_value=_FakeHttpResponse(b"/* lazy */"),
                ):
                    r_lazy = client.get(f"/echo/v1/assets/{relpath}")
                self.assertEqual(r_lazy.status_code, 200)
                self.assertEqual(r_lazy.content, b"/* lazy */")
                self.assertTrue(dest.is_file())

                # 4. Absent localement + échec réseau -> 302 CDN + WARNING
                dest.unlink()
                echo_assets._FAILED_AT.clear()
                with mock.patch(
                    "echo_assets.urllib.request.urlopen",
                    side_effect=urllib.error.URLError("offline"),
                ):
                    with self.assertLogs(level="WARNING"):
                        r_302 = client.get(
                            f"/echo/v1/assets/{relpath}",
                            follow_redirects=False,
                        )
                self.assertEqual(r_302.status_code, 302)
                self.assertEqual(
                    r_302.headers.get("location"),
                    "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js",
                )

                # 5. Mode local_only + fichier absent -> 404 sans appel ensure_asset_file ni 302
                with mock.patch.dict(os.environ, {"ECHO_ASSETS_MODE": "local_only"}):
                    with mock.patch("echo_assets.ensure_asset_file") as spy_ensure:
                        with self.assertLogs(level="WARNING"):
                            r_local_only = client.get(
                                f"/echo/v1/assets/{relpath}",
                                follow_redirects=False,
                            )
                self.assertEqual(spy_ensure.call_count, 0)
                self.assertEqual(r_local_only.status_code, 404)
                self.assertEqual(r_local_only.headers.get("cache-control"), "no-store")


class TestStaticCrossCuttingIntegration(unittest.TestCase):
    """Axe 7 : Contrôles statiques transversaux (Iframe, Playwright, Compose, Portails)."""

    def test_iframe_and_browser_worker_rewrite(self) -> None:
        iframe_src = (
            REPO_ROOT
            / "16-docker-echo-webui"
            / "src"
            / "lib"
            / "components"
            / "common"
            / "FullHeightIframe.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("rewriteAssetOrigin", iframe_src)
        self.assertNotIn("allow-same-origin", iframe_src)

        browser_src = (REPO_ROOT / "22-docker-browser-worker" / "browser_api.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("__ECHO_ASSETS_ORIGIN__/echo/v1/assets/", browser_src)

    def test_compose_mounts_and_bunkerweb_bypass(self) -> None:
        stack_yml = (REPO_ROOT / "01-config" / "stack-echo.yml").read_text(
            encoding="utf-8"
        )
        bw_yml = (REPO_ROOT / "01-config" / "bunkerweb-stack.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("/opt/ECHO/vendor-assets:/opt/ECHO/vendor-assets:rw", stack_yml)
        self.assertIn("/opt/ECHO/vendor-assets:/opt/ECHO/vendor-assets:ro", stack_yml)
        self.assertIn("echo/v1/(i18n|assets)/", stack_yml)
        self.assertIn("/opt/ECHO/vendor-assets:/opt/ECHO/vendor-assets:ro", bw_yml)

    def test_portals_have_no_hardcoded_cdn_urls(self) -> None:
        targets = (
            REPO_ROOT / "20-docker-admin-manager" / "templates" / "templates.py",
            REPO_ROOT / "27-docker-user-manager" / "templates" / "templates.py",
            REPO_ROOT / "24-docker-echo-auth-manager" / "templates" / "base.html",
        )
        for path in targets:
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("cdn.jsdelivr.net", content, msg=str(path))
            self.assertNotIn("fonts.googleapis.com", content, msg=str(path))


if __name__ == "__main__":
    unittest.main()
