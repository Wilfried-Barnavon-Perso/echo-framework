# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO - M4 ACADEMIC
VERSION : 6.26.5.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.26.5.1: Parallélisation arXiv + Semantic Scholar (déduplication) et normalisation country_code World Bank.
# 5.229.1.1: Ajout de l'import manquant xml.etree.ElementTree (ET).
# 5.228.9.1: Fallback d'import MCPServer (compatibilité MCP 1.x et 2.x).
# 5.226.18.0: Alignement sur le versioning global ECHO.
import asyncio
import json
import logging
import xml.etree.ElementTree as ET

import httpx

try:
    from mcp.server import MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer

from core.security import credentials_var

logger = logging.getLogger(__name__)


async def _fetch_arxiv(query: str) -> list[dict]:
    """Interroge l'API Atom arXiv et retourne les articles normalisés."""
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        response = await client.get(
            "https://export.arxiv.org/api/query",
            params={"search_query": f"all:{query}", "max_results": 5},
        )
        response.raise_for_status()

    root = ET.fromstring(response.text)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    results = []
    for entry in root.findall("atom:entry", ns):
        title_el = entry.find("atom:title", ns)
        abstract_el = entry.find("atom:summary", ns)
        author_el = entry.find("atom:author/atom:name", ns)
        published_el = entry.find("atom:published", ns)
        id_el = entry.find("atom:id", ns)

        published = published_el.text.strip() if published_el is not None and published_el.text else ""
        results.append(
            {
                "source": "arxiv",
                "title": title_el.text.strip().replace("\n", " ") if title_el is not None and title_el.text else "",
                "author": author_el.text.strip() if author_el is not None and author_el.text else "",
                "year": published[:4],
                "url": id_el.text.strip() if id_el is not None and id_el.text else "",
                "abstract": (
                    abstract_el.text.strip().replace("\n", " ")
                    if abstract_el is not None and abstract_el.text
                    else ""
                ),
            }
        )
    return results


async def _fetch_semantic_scholar(query: str, api_key: str) -> list[dict]:
    """Interroge Semantic Scholar Graph API (tolérant aux erreurs/429 isolées)."""
    headers = {"x-api-key": api_key} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            response = await client.get(
                "https://api.semanticscholar.org/graph/v1/paper/search",
                params={"query": query, "limit": 5, "fields": "title,authors,year,abstract,url"},
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
    except Exception as exc:
        logger.warning("Semantic Scholar indisponible (%s), poursuite avec arXiv.", exc)
        return []

    results = []
    for paper in data.get("data", []) or []:
        authors = paper.get("authors") or []
        first_author = authors[0].get("name", "") if authors and isinstance(authors[0], dict) else ""
        year_val = paper.get("year")
        results.append(
            {
                "source": "semantic_scholar",
                "title": (paper.get("title") or "").strip(),
                "author": first_author,
                "year": str(year_val) if year_val is not None else "",
                "url": paper.get("url") or "",
                "abstract": (paper.get("abstract") or "").strip(),
            }
        )
    return results


def register_academic_tools(mcp: MCPServer):

    @mcp.tool()
    async def search_academic_papers(query: str, domain: str = "computer_science") -> str:
        """Cherche des papiers de recherche en parallèle (arXiv + Semantic Scholar)."""
        _ = domain
        creds = credentials_var.get() or {}
        api_key = str(creds.get("api_key") or creds.get("semantic_scholar_key") or "").strip()

        arxiv_res, s2_res = await asyncio.gather(
            _fetch_arxiv(query),
            _fetch_semantic_scholar(query, api_key),
            return_exceptions=True,
        )

        arxiv_failed = isinstance(arxiv_res, Exception)
        if arxiv_failed:
            logger.warning("Échec arXiv (%s).", arxiv_res)
            arxiv_items = []
        else:
            arxiv_items = arxiv_res

        s2_items = [] if isinstance(s2_res, Exception) else s2_res

        if arxiv_failed and not s2_items:
            return json.dumps(
                [{"status": "error", "message": f"Échec de l'appel arXiv : {str(arxiv_res)}"}],
                ensure_ascii=False,
            )

        deduped = []
        seen_titles: set[str] = set()
        for item in [*arxiv_items, *s2_items]:
            norm_title = (item.get("title") or "").casefold().strip()
            if norm_title and norm_title in seen_titles:
                continue
            if norm_title:
                seen_titles.add(norm_title)
            deduped.append(item)
            if len(deduped) >= 8:
                break

        if not deduped:
            return json.dumps(
                [{"status": "not_found", "message": "Aucun papier trouvé pour cette requête."}],
                ensure_ascii=False,
            )

        return json.dumps(deduped, ensure_ascii=False)

    @mcp.tool()
    async def get_macro_indicators(country_code: str) -> str:
        """Récupère les indicateurs macro-économiques (World Bank)."""
        code = (country_code or "").strip().upper()
        url = f"https://api.worldbank.org/v2/country/{code}/indicator/NY.GDP.MKTP.CD?format=json&per_page=5"

        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(url)
                response.raise_for_status()
                return json.dumps(response.json(), ensure_ascii=False)

        except Exception as exc:
            return json.dumps(
                [{"status": "error", "message": f"Échec de l'appel World Bank : {str(exc)}"}],
                ensure_ascii=False,
            )
