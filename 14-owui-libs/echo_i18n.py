# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Internationalization
author: ECHO Framework
version: 6.64.1.1
description: Moteur i18n SSOT stdlib (6 langues, placeholders {{var}},
  résolution requête/utilisateur).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.64.1.1: Invalidation automatique du cache RAM _CATALOG_CACHE sur changement disque (st_mtime_ns, st_size).
# 6.38.1.1: resolve_backend_lang (meta > cookie > header > DB > env).
# 6.37.0.2: Ajout LANG_LABELS et resolve_backend_lang (cookie/header/meta/DB).
# 6.37.0.1: Moteur i18n SSOT stdlib (6 langues, {{var}}, locale/tz).

from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Mapping, Optional

SUPPORTED_LANGS: tuple[str, ...] = ("fr", "en", "es", "de", "it", "pt")
MASTER_LANG: str = "fr"
FALLBACK_LANG: str = "en"
BCP47_BY_LANG: dict[str, str] = {
    "fr": "fr-FR",
    "en": "en-US",
    "es": "es-ES",
    "de": "de-DE",
    "it": "it-IT",
    "pt": "pt-PT",
}
LANG_LABELS: dict[str, str] = {
    "fr": "Français",
    "en": "English",
    "es": "Español",
    "de": "Deutsch",
    "it": "Italiano",
    "pt": "Português",
}
LOCALES_DIR: str = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "locales"
)
ECHO_LOCALE_COOKIE_NAME: str = "echo_locale"

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
_BCP47_2X2_RE = re.compile(r"^([a-zA-Z]{2})[-_]([a-zA-Z]{2})$")
_SENTINELS = frozenset({"", "unknown", "inconnu", "none"})

_CATALOG_CACHE: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}
_CATALOG_LOCK = threading.Lock()


def get_default_locale() -> str:
    """Retourne la locale BCP-47 par défaut depuis ECHO_DEFAULT_LOCALE."""
    return os.getenv("ECHO_DEFAULT_LOCALE", "en-US").strip() or "en-US"


def _parse_accept_language(raw: str) -> list[tuple[float, str]]:
    """Parse une chaîne BCP-47 ou Accept-Language en couples (q, tag) triés."""
    candidates: list[tuple[float, int, str]] = []
    for idx, item in enumerate(raw.split(",")):
        parts = [p.strip() for p in item.split(";")]
        tag = parts[0] if parts else ""
        if not tag or tag == "*":
            continue
        quality = 1.0
        invalid_q = False
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    quality = float(param[2:].strip())
                except ValueError:
                    invalid_q = True
                break
        if invalid_q or quality <= 0.0:
            continue
        candidates.append((quality, idx, tag))
    candidates.sort(key=lambda entry: (-entry[0], entry[1]))
    return [(q, tag) for q, _idx, tag in candidates]


def normalize_lang(
    raw: Optional[str], default: str = FALLBACK_LANG
) -> str:
    """Normalise vers SUPPORTED_LANGS depuis BCP-47 ou Accept-Language."""
    if not raw or not isinstance(raw, str):
        return default
    stripped = raw.strip()
    if not stripped:
        return default
    for _q, tag in _parse_accept_language(stripped):
        primary = tag.replace("_", "-").split("-")[0].strip().lower()
        if primary in SUPPORTED_LANGS:
            return primary
    return default


def normalize_bcp47(
    raw: Optional[str], default: str = "en-US"
) -> str:
    """Normalise une chaîne de langue ou Accept-Language en BCP-47 xx-YY."""
    if not raw or not isinstance(raw, str):
        return default
    stripped = raw.strip()
    if not stripped:
        return default

    if "," in stripped or ";" in stripped:
        parsed = _parse_accept_language(stripped)
        if not parsed:
            return default
        candidate = parsed[0][1]
    else:
        candidate = stripped

    match = _BCP47_2X2_RE.match(candidate)
    if match:
        return f"{match.group(1).lower()}-{match.group(2).upper()}"
    code = candidate.lower()
    if len(code) == 2 and code in BCP47_BY_LANG:
        return BCP47_BY_LANG[code]
    return default


def build_accept_language(bcp47: str) -> str:
    """Construit un en-tête Accept-Language pondéré depuis un BCP-47."""
    norm = normalize_bcp47(bcp47)
    primary = norm.split("-")[0].lower()
    if primary == "en":
        return f"{norm},en;q=0.9"
    return f"{norm},{primary};q=0.9,en-US;q=0.8,en;q=0.7"


def load_catalog(lang: str) -> dict[str, str]:
    """Charge et met en cache le catalogue JSON avec invalidation auto (mtime_ns, size)."""
    norm = normalize_lang(lang, default="")
    if not norm:
        return {}
    path = os.path.join(LOCALES_DIR, f"{norm}.json")
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        with _CATALOG_LOCK:
            _CATALOG_CACHE.pop(norm, None)
        return {}
    with _CATALOG_LOCK:
        cached = _CATALOG_CACHE.get(norm)
        if cached is not None and cached[0] == sig:
            return dict(cached[1])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        normalized = {str(k): str(v) for k, v in data.items()}
        _CATALOG_CACHE[norm] = (sig, normalized)
        return dict(normalized)


def reload_catalogs() -> None:
    """Vide le cache mémoire des catalogues i18n."""
    with _CATALOG_LOCK:
        _CATALOG_CACHE.clear()


def get_catalog(
    lang: Optional[str] = None,
    prefixes: Optional[tuple[str, ...]] = None,
) -> dict[str, str]:
    """Retourne le catalogue fusionné (fallback + langue) par préfixes."""
    merged = dict(load_catalog(FALLBACK_LANG))
    merged.update(load_catalog(normalize_lang(lang)))
    if prefixes:
        return {k: v for k, v in merged.items() if k.startswith(prefixes)}
    return merged


def t(key: str, lang: Optional[str] = None, **kwargs: Any) -> str:
    """Traduit une clé avec repli FALLBACK_LANG puis clé brute et {{var}}."""
    norm = normalize_lang(lang)
    catalog = load_catalog(norm)
    text = catalog.get(key)
    if text is None and norm != FALLBACK_LANG:
        text = load_catalog(FALLBACK_LANG).get(key)
    if text is None:
        text = str(key)
    if not kwargs:
        return text
    return _PLACEHOLDER_RE.sub(
        lambda m: (
            str(kwargs[m.group(1)]) if m.group(1) in kwargs else m.group(0)
        ),
        text,
    )


def resolve_request_lang(
    request_headers: Optional[Mapping[str, str]],
    cookies: Optional[Mapping[str, str]] = None,
) -> str:
    """Résout la langue d'une requête (cookie > Accept-Language > défaut)."""
    if cookies:
        cookie_val = cookies.get(ECHO_LOCALE_COOKIE_NAME)
        cookie_lang = normalize_lang(cookie_val, default="")
        if cookie_lang:
            return cookie_lang
    if request_headers:
        for h_key, h_val in request_headers.items():
            if isinstance(h_key, str) and h_key.lower() == "accept-language":
                header_lang = normalize_lang(h_val, default="")
                if header_lang:
                    return header_lang
                break
    return normalize_lang(get_default_locale())


def _clean_sentinel(value: Any) -> str:
    """Nettoie une valeur en ignorant les sentinelles vides/unknown."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in _SENTINELS:
        return ""
    return text


def resolve_user_locale_tz(
    user_id: Optional[str],
    meta_vars: Optional[Mapping[str, Any]] = None,
) -> tuple[str, str]:
    """Résout (locale_bcp47, timezone) via meta_vars, DB ou env."""
    raw_locale = (
        _clean_sentinel(meta_vars.get("{{USER_LANGUAGE}}"))
        if meta_vars
        else ""
    )
    raw_tz = (
        _clean_sentinel(meta_vars.get("{{CURRENT_TIMEZONE}}"))
        if meta_vars
        else ""
    )

    if (not raw_locale or not raw_tz) and user_id:
        try:
            from echo_state_manager import EchoStateManager

            mgr = EchoStateManager(user_id)
            if not raw_locale:
                raw_locale = _clean_sentinel(mgr.get_setting("user_locale"))
            if not raw_tz:
                raw_tz = _clean_sentinel(mgr.get_setting("user_timezone"))
        except Exception:
            pass

    if not raw_locale:
        raw_locale = get_default_locale()
    if not raw_tz:
        raw_tz = _clean_sentinel(os.getenv("TZ", "UTC")) or "UTC"

    return normalize_bcp47(raw_locale), raw_tz


def resolve_backend_lang(
    request: Any = None,
    user_id: Optional[str] = None,
    meta_vars: Optional[Mapping[str, Any]] = None,
) -> str:
    """Résout la langue 2 lettres (meta > cookie > header > DB > env)."""
    if meta_vars:
        mv_raw = _clean_sentinel(meta_vars.get("{{USER_LANGUAGE}}"))
        if mv_raw:
            mv_lang = normalize_lang(mv_raw, default="")
            if mv_lang:
                return mv_lang

    if request is not None:
        cookies = getattr(request, "cookies", None)
        if cookies and hasattr(cookies, "get"):
            cookie_val = _clean_sentinel(cookies.get(ECHO_LOCALE_COOKIE_NAME))
            if cookie_val:
                cookie_lang = normalize_lang(cookie_val, default="")
                if cookie_lang:
                    return cookie_lang
        headers = getattr(request, "headers", None)
        if headers and hasattr(headers, "items"):
            for h_key, h_val in headers.items():
                if (
                    isinstance(h_key, str)
                    and h_key.lower() == "accept-language"
                ):
                    hdr_val = _clean_sentinel(h_val)
                    if hdr_val:
                        hdr_lang = normalize_lang(hdr_val, default="")
                        if hdr_lang:
                            return hdr_lang
                    break

    if user_id:
        try:
            from echo_state_manager import EchoStateManager

            mgr = EchoStateManager(user_id)
            db_raw = _clean_sentinel(mgr.get_setting("user_locale"))
            if db_raw:
                db_lang = normalize_lang(db_raw, default="")
                if db_lang:
                    return db_lang
        except Exception:
            pass

    return normalize_lang(get_default_locale())
