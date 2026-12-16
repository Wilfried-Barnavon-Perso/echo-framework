# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Vendor Assets SSOT & Local Mirror
author: Wilfried BARNAVON
version: 6.48.1.2
description: Registre SSOT des assets CDN tiers, résolution résiliente (local_first/cdn_fallback), synchronisation atomique et purge.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.48.1.2: Ajout du signal asynchrone window.__ECHO_VENDOR_READY__/__echoOnVendorReady en cdn_fallback et du double src CSS Inter (CDN + repli local).
# 6.48.1.1: Création du registre SSOT ECHO_VENDOR_ASSETS (20 fichiers), moteur de synchronisation atomique, prune et helpers HTML/CSP.

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import html
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional, Sequence
import urllib.request

logger = logging.getLogger("echo.assets")

# ==============================================================================
# CONSTANTES & CONFIGURATION DYNAMIQUE
# ==============================================================================

ECHO_ASSETS_ORIGIN_TOKEN = "__ECHO_ASSETS_ORIGIN__"
ECHO_ASSETS_PUBLIC_PREFIX = "/echo/v1/assets"
ECHO_ASSETS_DEFAULT_LOCAL_PREFIX = f"{ECHO_ASSETS_ORIGIN_TOKEN}{ECHO_ASSETS_PUBLIC_PREFIX}"
ECHO_ASSETS_PORTAL_PREFIX = "/vendor-assets"

ECHO_ASSETS_VALID_MODES = ("local_first", "cdn_fallback", "local_only", "cdn_only")
ECHO_ASSETS_DEFAULT_MODE = "local_first"

ECHO_ASSETS_MAX_FILE_BYTES = 25 * 1024 * 1024
ECHO_ASSETS_FAILURE_COOLDOWN_SEC = 300.0
ECHO_VENDOR_ASSETS_DEFAULT_DIR = "/opt/ECHO/vendor-assets"

_PART_STALE_TTL_SEC = 600.0
_DOWNLOAD_CHUNK_BYTES = 65536
_INTER_FONT_KEYS = (
    ("inter_font_300", 300),
    ("inter_font_400", 400),
    ("inter_font_500", 500),
    ("inter_font_600", 600),
)

_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: dict[str, threading.Lock] = {}
_FAILED_AT: dict[str, float] = {}


def get_vendor_assets_dir(base_dir: Optional[Path] = None) -> Path:
    """Retourne le répertoire racine du miroir local des assets tiers."""
    if base_dir is not None:
        return Path(base_dir)
    return Path(os.getenv("ECHO_VENDOR_ASSETS_DIR") or ECHO_VENDOR_ASSETS_DEFAULT_DIR)


def get_assets_mode(mode: Optional[str] = None) -> str:
    """Retourne le mode de résolution des assets normalisé (repli sur local_first)."""
    raw = mode if (mode is not None and str(mode).strip() != "") else os.getenv("ECHO_ASSETS_MODE")
    normalized = (raw or ECHO_ASSETS_DEFAULT_MODE).strip().lower()
    if normalized not in ECHO_ASSETS_VALID_MODES:
        logger.warning(
            "[ECHO-ASSETS] Mode invalide '%s', repli sur '%s'",
            normalized,
            ECHO_ASSETS_DEFAULT_MODE,
        )
        return ECHO_ASSETS_DEFAULT_MODE
    return normalized


def guess_media_type(relpath: str) -> str:
    """Déduit le type MIME simple à partir de l'extension du fichier."""
    lower = (relpath or "").lower()
    if lower.endswith(".js"):
        return "application/javascript"
    if lower.endswith(".css"):
        return "text/css"
    if lower.endswith(".woff2"):
        return "font/woff2"
    if lower.endswith(".woff"):
        return "font/woff"
    return "application/octet-stream"


# ==============================================================================
# MODÈLES & CATALOGUE SSOT
# ==============================================================================


@dataclass(frozen=True)
class AssetFileSpec:
    """Spécification unitaire d'un fichier d'asset tiers."""

    relpath: str
    cdn_url: str
    media_type: str
    sha256: str = ""


@dataclass(frozen=True)
class AssetSpec:
    """Spécification logique d'un asset et de ses sous-ressources éventuelles."""

    key: str
    kind: str
    version: str
    primary: AssetFileSpec
    sub_assets: tuple[AssetFileSpec, ...] = ()


def _make_spec(
    key: str,
    kind: str,
    version: str,
    relpath: str,
    cdn_url: str,
    sub_assets: tuple[AssetFileSpec, ...] = (),
) -> AssetSpec:
    return AssetSpec(
        key=key,
        kind=kind,
        version=version,
        primary=AssetFileSpec(
            relpath=relpath,
            cdn_url=cdn_url,
            media_type=guess_media_type(relpath),
        ),
        sub_assets=sub_assets,
    )


ECHO_VENDOR_ASSETS: dict[str, AssetSpec] = {
    "html_to_image": _make_spec(
        key="html_to_image",
        kind="js",
        version="1.11.11",
        relpath="html-to-image/1.11.11/html-to-image.js",
        cdn_url="https://cdn.jsdelivr.net/npm/html-to-image@1.11.11/dist/html-to-image.js",
    ),
    "d3": _make_spec(
        key="d3",
        kind="js",
        version="7.9.2",
        relpath="d3/7.9.2/d3.min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/d3@7.9.2/dist/d3.min.js",
    ),
    "markmap_view": _make_spec(
        key="markmap_view",
        kind="js",
        version="0.18.13",
        relpath="markmap-view/0.18.13/index.js",
        cdn_url="https://cdn.jsdelivr.net/npm/markmap-view@0.18.13/dist/browser/index.js",
    ),
    "markmap_lib": _make_spec(
        key="markmap_lib",
        kind="js",
        version="0.18.13",
        relpath="markmap-lib/0.18.13/index.iife.js",
        cdn_url="https://cdn.jsdelivr.net/npm/markmap-lib@0.18.13/dist/browser/index.iife.js",
    ),
    "mermaid": _make_spec(
        key="mermaid",
        kind="js",
        version="11.17.2",
        relpath="mermaid/11.17.2/mermaid.min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js",
    ),
    "echarts": _make_spec(
        key="echarts",
        kind="js",
        version="5.6.0",
        relpath="echarts/5.6.0/echarts.min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.min.js",
    ),
    "echarts_gl": _make_spec(
        key="echarts_gl",
        kind="js",
        version="2.1.0",
        relpath="echarts-gl/2.1.0/echarts-gl.min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/echarts-gl@2.1.0/dist/echarts-gl.min.js",
    ),
    "maplibre_css": _make_spec(
        key="maplibre_css",
        kind="css",
        version="4.7.1",
        relpath="maplibre-gl/4.7.1/maplibre-gl.css",
        cdn_url="https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.css",
    ),
    "maplibre_js": _make_spec(
        key="maplibre_js",
        kind="js",
        version="4.7.1",
        relpath="maplibre-gl/4.7.1/maplibre-gl.js",
        cdn_url="https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.js",
    ),
    "smiles_drawer": _make_spec(
        key="smiles_drawer",
        kind="js",
        version="2.0.1",
        relpath="smiles-drawer/2.0.1/smiles-drawer.min.js",
        cdn_url="https://unpkg.com/smiles-drawer@2.0.1/dist/smiles-drawer.min.js",
    ),
    "plotly": _make_spec(
        key="plotly",
        kind="js",
        version="2.33.0",
        relpath="plotly/2.33.0/plotly-2.33.0.min.js",
        cdn_url="https://cdn.plot.ly/plotly-2.33.0.min.js",
    ),
    "jquery": _make_spec(
        key="jquery",
        kind="js",
        version="3.7.1",
        relpath="jquery/3.7.1/jquery.min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/jquery@3.7.1/dist/jquery.min.js",
    ),
    "3dmol": _make_spec(
        key="3dmol",
        kind="js",
        version="2.4.2",
        relpath="3dmol/2.4.2/3Dmol-min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/3dmol@2.4.2/build/3Dmol-min.js",
    ),
    "bootstrap_css": _make_spec(
        key="bootstrap_css",
        kind="css",
        version="5.3.0",
        relpath="bootstrap/5.3.0/bootstrap.min.css",
        cdn_url="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css",
    ),
    "bootstrap_js": _make_spec(
        key="bootstrap_js",
        kind="js",
        version="5.3.0",
        relpath="bootstrap/5.3.0/bootstrap.bundle.min.js",
        cdn_url="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js",
    ),
    "bootstrap_icons_css": _make_spec(
        key="bootstrap_icons_css",
        kind="css",
        version="1.10.5",
        relpath="bootstrap-icons/1.10.5/font/bootstrap-icons.css",
        cdn_url="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.10.5/font/bootstrap-icons.css",
        sub_assets=(
            AssetFileSpec(
                relpath="bootstrap-icons/1.10.5/font/fonts/bootstrap-icons.woff2",
                cdn_url="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.10.5/font/fonts/bootstrap-icons.woff2",
                media_type="font/woff2",
            ),
            AssetFileSpec(
                relpath="bootstrap-icons/1.10.5/font/fonts/bootstrap-icons.woff",
                cdn_url="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.10.5/font/fonts/bootstrap-icons.woff",
                media_type="font/woff",
            ),
        ),
    ),
    "inter_font_300": _make_spec(
        key="inter_font_300",
        kind="font",
        version="5.0.16",
        relpath="fontsource-inter/5.0.16/inter-latin-300-normal.woff2",
        cdn_url="https://cdn.jsdelivr.net/npm/@fontsource/inter@5.0.16/files/inter-latin-300-normal.woff2",
    ),
    "inter_font_400": _make_spec(
        key="inter_font_400",
        kind="font",
        version="5.0.16",
        relpath="fontsource-inter/5.0.16/inter-latin-400-normal.woff2",
        cdn_url="https://cdn.jsdelivr.net/npm/@fontsource/inter@5.0.16/files/inter-latin-400-normal.woff2",
    ),
    "inter_font_500": _make_spec(
        key="inter_font_500",
        kind="font",
        version="5.0.16",
        relpath="fontsource-inter/5.0.16/inter-latin-500-normal.woff2",
        cdn_url="https://cdn.jsdelivr.net/npm/@fontsource/inter@5.0.16/files/inter-latin-500-normal.woff2",
    ),
    "inter_font_600": _make_spec(
        key="inter_font_600",
        kind="font",
        version="5.0.16",
        relpath="fontsource-inter/5.0.16/inter-latin-600-normal.woff2",
        cdn_url="https://cdn.jsdelivr.net/npm/@fontsource/inter@5.0.16/files/inter-latin-600-normal.woff2",
    ),
}

_ALLOWED_FILES_BY_RELPATH: dict[str, AssetFileSpec] = {}
for _spec in ECHO_VENDOR_ASSETS.values():
    _ALLOWED_FILES_BY_RELPATH[_spec.primary.relpath] = _spec.primary
    for _sub in _spec.sub_assets:
        _ALLOWED_FILES_BY_RELPATH[_sub.relpath] = _sub


# ==============================================================================
# WHITELIST, RÉSOLUTION LOCALE & RENDERING HTML/CSP
# ==============================================================================


def resolve_allowed_relpath(relpath: str) -> Optional[AssetFileSpec]:
    """Valide un chemin relatif contre la whitelist SSOT (anti path-traversal)."""
    if not isinstance(relpath, str) or not relpath:
        return None
    if "\x00" in relpath or "\\" in relpath or relpath.startswith("/"):
        return None
    segments = relpath.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return None
    return _ALLOWED_FILES_BY_RELPATH.get(relpath)


def get_asset_spec(key: str) -> AssetSpec:
    """Retourne la spécification SSOT d'un asset (lève KeyError si inconnu)."""
    return ECHO_VENDOR_ASSETS[key]


def get_local_file_path(relpath: str, base_dir: Optional[Path] = None) -> Optional[Path]:
    """Retourne le chemin local résolu s'il est autorisé, régulier, non vide et confiné."""
    spec = resolve_allowed_relpath(relpath)
    if spec is None:
        return None
    root = get_vendor_assets_dir(base_dir)
    if not root.exists():
        return None
    try:
        root_resolved = root.resolve()
        candidate = root_resolved.joinpath(*spec.relpath.split("/")).resolve()
        if not candidate.is_relative_to(root_resolved):
            return None
        if not candidate.is_file():
            return None
        if candidate.stat().st_size <= 0:
            return None
        return candidate
    except OSError:
        return None


def is_asset_available(key: str, base_dir: Optional[Path] = None) -> bool:
    """Indique si l'asset principal et toutes ses sous-ressources sont présents localement."""
    spec = get_asset_spec(key)
    if get_local_file_path(spec.primary.relpath, base_dir=base_dir) is None:
        return False
    return all(
        get_local_file_path(sub.relpath, base_dir=base_dir) is not None
        for sub in spec.sub_assets
    )


def build_local_url(key: str, local_prefix: str = ECHO_ASSETS_DEFAULT_LOCAL_PREFIX) -> str:
    """Construit l'URL locale de l'asset principal selon le préfixe fourni."""
    spec = get_asset_spec(key)
    return f"{local_prefix.rstrip('/')}/{spec.primary.relpath}"


def resolve_asset_url(
    key: str,
    local_prefix: str = ECHO_ASSETS_DEFAULT_LOCAL_PREFIX,
    mode: Optional[str] = None,
    base_dir: Optional[Path] = None,
) -> str:
    """Résout l'URL d'un asset selon la politique active."""
    spec = get_asset_spec(key)
    effective_mode = get_assets_mode(mode)

    if effective_mode in ("cdn_only", "cdn_fallback"):
        return spec.primary.cdn_url

    if effective_mode == "local_only":
        if not is_asset_available(key, base_dir=base_dir):
            logger.warning(
                "[ECHO-ASSETS] Mode local_only mais asset absent pour '%s' (%s)",
                key,
                spec.primary.relpath,
            )
        return build_local_url(key, local_prefix=local_prefix)

    # Mode local_first
    if is_asset_available(key, base_dir=base_dir):
        return build_local_url(key, local_prefix=local_prefix)

    logger.warning(
        "[ECHO-ASSETS] Fallback CDN pour '%s' (fichier local absent: %s) -> %s",
        key,
        spec.primary.relpath,
        spec.primary.cdn_url,
    )
    return spec.primary.cdn_url


def _escape_js_single_quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def render_asset_tags(
    keys: Sequence[str],
    local_prefix: str = ECHO_ASSETS_DEFAULT_LOCAL_PREFIX,
    mode: Optional[str] = None,
    base_dir: Optional[Path] = None,
) -> tuple[str, str]:
    """Génère les balises HTML séparées (css_html, js_html) pour une liste de clés d'assets."""
    effective_mode = get_assets_mode(mode)
    deduped_keys = list(dict.fromkeys(keys))

    css_keys: list[str] = []
    js_keys: list[str] = []
    for key in deduped_keys:
        spec = get_asset_spec(key)
        if spec.kind == "css":
            css_keys.append(key)
        elif spec.kind == "js":
            js_keys.append(key)
        else:
            logger.warning(
                "[ECHO-ASSETS] Asset '%s' de type '%s' ignoré dans render_asset_tags",
                key,
                spec.kind,
            )

    if effective_mode != "cdn_fallback":
        css_tags = [
            f'<link rel="stylesheet" href="{html.escape(resolve_asset_url(k, local_prefix=local_prefix, mode=effective_mode, base_dir=base_dir), quote=True)}">'
            for k in css_keys
        ]
        js_tags = [
            f'<script src="{html.escape(resolve_asset_url(k, local_prefix=local_prefix, mode=effective_mode, base_dir=base_dir), quote=True)}"></script>'
            for k in js_keys
        ]
        return "\n".join(css_tags), "\n".join(js_tags)

    # Mode cdn_fallback : bascule navigateur vers le miroir local sur erreur CDN
    css_tags = []
    for key in css_keys:
        spec = get_asset_spec(key)
        cdn_attr = html.escape(spec.primary.cdn_url, quote=True)
        local_url = build_local_url(key, local_prefix=local_prefix)
        local_js_attr = html.escape(_escape_js_single_quoted(local_url), quote=True)
        css_tags.append(
            f'<link rel="stylesheet" href="{cdn_attr}" '
            f'onerror="this.onerror=null;console.warn(\'[ECHO-ASSETS] CSS CDN fallback:\',this.href);this.href=\'{local_js_attr}\';">'
        )

    js_html = ""
    if js_keys:
        pairs = [
            [
                get_asset_spec(key).primary.cdn_url,
                build_local_url(key, local_prefix=local_prefix),
            ]
            for key in js_keys
        ]
        # Échapper </ pour empêcher la fermeture prématurée de la balise <script>.
        pairs_json = json.dumps(pairs, separators=(",", ":")).replace("</", "<\\/")
        js_html = (
            "<script>"
            "(function(){"
            "window.__ECHO_VENDOR_READY__=false;"
            "window.__ECHO_VENDOR_QUEUE__=window.__ECHO_VENDOR_QUEUE__||[];"
            "window.__echoOnVendorReady=function(fn){"
            "if(typeof fn!=='function')return;"
            "if(window.__ECHO_VENDOR_READY__){try{fn();}catch(e){console.error(e);}}"
            "else{window.__ECHO_VENDOR_QUEUE__.push(fn);}"
            "};"
            f"var q={pairs_json};var i=0;"
            "function next(){"
            "if(i>=q.length){"
            "window.__ECHO_VENDOR_READY__=true;"
            "var cbs=window.__ECHO_VENDOR_QUEUE__.splice(0);"
            "for(var k=0;k<cbs.length;k++){try{cbs[k]();}catch(e){console.error(e);}}"
            "return;"
            "}"
            "var p=q[i++],s=document.createElement('script');"
            "s.src=p[0];s.async=false;s.onload=next;"
            "s.onerror=function(){"
            "console.warn('[ECHO-ASSETS] JS CDN fallback:',p[0],'->',p[1]);"
            "var f=document.createElement('script');"
            "f.src=p[1];f.async=false;f.onload=next;f.onerror=next;"
            "(document.head||document.documentElement).appendChild(f);"
            "};"
            "(document.head||document.documentElement).appendChild(s);"
            "}"
            "next();"
            "})();"
            "</script>"
        )

    return "\n".join(css_tags), js_html


def render_inter_font_css(
    local_prefix: str = ECHO_ASSETS_PORTAL_PREFIX,
    mode: Optional[str] = None,
    base_dir: Optional[Path] = None,
) -> str:
    """Retourne les règles @font-face locales Inter ou le repli Google Fonts."""
    effective_mode = get_assets_mode(mode)
    all_local = all(
        is_asset_available(key, base_dir=base_dir) for key, _ in _INTER_FONT_KEYS
    )

    if effective_mode == "local_only" or (effective_mode == "local_first" and all_local):
        rules = []
        for key, weight in _INTER_FONT_KEYS:
            url = build_local_url(key, local_prefix=local_prefix)
            rules.append(
                "@font-face {\n"
                "  font-family: 'Inter';\n"
                "  font-style: normal;\n"
                f"  font-weight: {weight};\n"
                "  font-display: swap;\n"
                f"  src: url('{url}') format('woff2');\n"
                "}"
            )
        return "\n".join(rules)

    if effective_mode == "cdn_fallback":
        rules = []
        for key, weight in _INTER_FONT_KEYS:
            cdn_url = get_asset_spec(key).primary.cdn_url
            local_url = build_local_url(key, local_prefix=local_prefix)
            rules.append(
                "@font-face {\n"
                "  font-family: 'Inter';\n"
                "  font-style: normal;\n"
                f"  font-weight: {weight};\n"
                "  font-display: swap;\n"
                f"  src: url('{cdn_url}') format('woff2'), url('{local_url}') format('woff2');\n"
                "}"
            )
        return "\n".join(rules)

    if effective_mode == "local_first":
        logger.warning(
            "[ECHO-ASSETS] Fallback Google Fonts Inter (polices locales absentes)"
        )
    return "@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600&display=swap');"


def build_html_engine_csp(local_prefix: str = ECHO_ASSETS_DEFAULT_LOCAL_PREFIX) -> str:
    """Construit la directive CSP du moteur libre html (CDN + miroir local html-to-image)."""
    cdn_url = get_asset_spec("html_to_image").primary.cdn_url
    local_url = build_local_url("html_to_image", local_prefix=local_prefix)
    return (
        "default-src 'none'; "
        f"script-src 'unsafe-inline' {cdn_url} {local_url}; "
        "style-src 'unsafe-inline'; "
        "img-src data: blob:; "
        "font-src data:; "
        "connect-src 'none';"
    )


# ==============================================================================
# SYNCHRONISATION ATOMIQUE, PURGE & DIAGNOSTIC
# ==============================================================================


def _get_file_lock(relpath: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _FILE_LOCKS.get(relpath)
        if lock is None:
            lock = threading.Lock()
            _FILE_LOCKS[relpath] = lock
        return lock


def ensure_asset_file(
    relpath: str,
    base_dir: Optional[Path] = None,
    timeout_sec: float = 12.0,
    force: bool = False,
) -> Optional[Path]:
    """Télécharge atomiquement un fichier autorisé vers le miroir local avec cooldown d'échec."""
    spec = resolve_allowed_relpath(relpath)
    if spec is None:
        return None

    lock = _get_file_lock(spec.relpath)
    with lock:
        if not force:
            existing = get_local_file_path(spec.relpath, base_dir=base_dir)
            if existing is not None:
                return existing
            failed_at = _FAILED_AT.get(spec.relpath)
            if failed_at is not None and (time.monotonic() - failed_at) < ECHO_ASSETS_FAILURE_COOLDOWN_SEC:
                return None

        root = get_vendor_assets_dir(base_dir)
        dest = root.joinpath(*spec.relpath.split("/"))
        part = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.part")

        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            hasher = hashlib.sha256()
            total_bytes = 0

            with urllib.request.urlopen(spec.cdn_url, timeout=timeout_sec) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise RuntimeError(f"HTTP {status}")
                with open(part, "wb") as handle:
                    while True:
                        chunk = resp.read(_DOWNLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > ECHO_ASSETS_MAX_FILE_BYTES:
                            raise ValueError(
                                f"Taille maximale dépassée ({total_bytes} > {ECHO_ASSETS_MAX_FILE_BYTES})"
                            )
                        hasher.update(chunk)
                        handle.write(chunk)

            if total_bytes <= 0:
                raise ValueError("Fichier téléchargé vide")
            if spec.sha256:
                digest = hasher.hexdigest().lower()
                if digest != spec.sha256.lower():
                    raise ValueError(
                        f"Empreinte SHA-256 invalide (attendu={spec.sha256}, obtenu={digest})"
                    )

            os.replace(part, dest)
            try:
                os.chmod(dest, 0o644)
            except OSError:
                pass
            _FAILED_AT.pop(spec.relpath, None)
            return dest.resolve()
        except Exception as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            _FAILED_AT[spec.relpath] = time.monotonic()
            logger.warning(
                "[ECHO-ASSETS] Echec téléchargement '%s' (%s): %s",
                spec.relpath,
                spec.cdn_url,
                exc,
            )
            return None


def prune_orphaned_assets(base_dir: Optional[Path] = None) -> list[str]:
    """Supprime les fichiers non référencés par la whitelist et les répertoires vides."""
    root = get_vendor_assets_dir(base_dir)
    if not root.exists():
        return []

    root_resolved = root.resolve()
    now = time.time()
    removed: list[str] = []

    for dirpath, _dirnames, filenames in os.walk(root_resolved, topdown=False):
        current_dir = Path(dirpath)
        for fname in filenames:
            file_path = current_dir / fname
            relpath = file_path.relative_to(root_resolved).as_posix()

            if fname.startswith(".") and fname.endswith(".part"):
                try:
                    age = now - file_path.stat().st_mtime
                    if age < _PART_STALE_TTL_SEC:
                        continue
                except OSError:
                    continue

            if relpath not in _ALLOWED_FILES_BY_RELPATH:
                try:
                    file_path.unlink()
                    removed.append(relpath)
                except OSError:
                    pass

        if current_dir != root_resolved:
            try:
                if not any(current_dir.iterdir()):
                    current_dir.rmdir()
            except OSError:
                pass

    return sorted(removed)


def sync_vendor_assets(
    base_dir: Optional[Path] = None,
    prune: bool = True,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Synchronise le miroir local avec le catalogue SSOT et purge les orphelins."""
    root = get_vendor_assets_dir(base_dir)
    root.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    skipped = 0
    failed: list[str] = []

    for relpath in _ALLOWED_FILES_BY_RELPATH:
        if get_local_file_path(relpath, base_dir=root) is not None:
            skipped += 1
            continue
        res = ensure_asset_file(relpath, base_dir=root, timeout_sec=timeout_sec, force=True)
        if res is not None:
            downloaded += 1
        else:
            failed.append(relpath)

    pruned = prune_orphaned_assets(base_dir=root) if prune else []

    if failed:
        logger.warning(
            "[ECHO-ASSETS] Synchronisation incomplète (%d téléchargés, %d présents, %d échecs: %s)",
            downloaded,
            skipped,
            len(failed),
            ", ".join(failed),
        )
    else:
        logger.info(
            "[ECHO-ASSETS] Synchronisation terminée (%d téléchargés, %d présents, %d purgés)",
            downloaded,
            skipped,
            len(pruned),
        )

    return {
        "base_dir": str(root),
        "total": len(_ALLOWED_FILES_BY_RELPATH),
        "downloaded": downloaded,
        "skipped": skipped,
        "failed": failed,
        "pruned": pruned,
    }


def get_assets_status(base_dir: Optional[Path] = None) -> dict[str, Any]:
    """Retourne un état détaillé des assets locaux et du catalogue SSOT."""
    root = get_vendor_assets_dir(base_dir)
    present_files = 0
    missing_files: list[str] = []

    for relpath in _ALLOWED_FILES_BY_RELPATH:
        if get_local_file_path(relpath, base_dir=root) is not None:
            present_files += 1
        else:
            missing_files.append(relpath)

    assets_detail: dict[str, dict[str, Any]] = {}
    for key, spec in ECHO_VENDOR_ASSETS.items():
        assets_detail[key] = {
            "kind": spec.kind,
            "version": spec.version,
            "available": is_asset_available(key, base_dir=root),
            "relpath": spec.primary.relpath,
            "sub_assets": [sub.relpath for sub in spec.sub_assets],
        }

    return {
        "base_dir": str(root),
        "mode": get_assets_mode(),
        "total_assets": len(ECHO_VENDOR_ASSETS),
        "total_files": len(_ALLOWED_FILES_BY_RELPATH),
        "present_files": present_files,
        "missing_files": missing_files,
        "assets": assets_detail,
    }


def main(argv: Optional[list[str]] = None) -> int:
    """Point d'entrée CLI pour la gestion du miroir local des assets tiers."""
    parser = argparse.ArgumentParser(
        prog="echo_assets",
        description="Gestion du miroir local ECHO Vendor Assets.",
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=None,
        help="Répertoire cible du miroir local (défaut: ECHO_VENDOR_ASSETS_DIR ou /opt/ECHO/vendor-assets).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    sync_parser = subparsers.add_parser("sync", help="Télécharge les assets manquants.")
    sync_parser.add_argument(
        "--no-prune",
        action="store_true",
        help="Désactive la suppression des fichiers orphelins.",
    )
    sync_parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Timeout HTTP par fichier en secondes (défaut: 15.0).",
    )

    subparsers.add_parser("status", help="Affiche l'état du miroir local.")
    subparsers.add_parser("prune", help="Supprime les fichiers orphelins hors catalogue.")

    args = parser.parse_args(argv)
    if args.command == "sync":
        result = sync_vendor_assets(
            base_dir=args.base_dir,
            prune=not args.no_prune,
            timeout_sec=args.timeout,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 1 if result["failed"] else 0

    if args.command == "status":
        result = get_assets_status(base_dir=args.base_dir)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "prune":
        pruned = prune_orphaned_assets(base_dir=args.base_dir)
        print(
            json.dumps(
                {"base_dir": str(get_vendor_assets_dir(args.base_dir)), "pruned": pruned},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
