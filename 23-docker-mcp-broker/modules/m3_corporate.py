# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO - M3 CORPORATE
VERSION : 6.26.5.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.26.5.1: Cascade Pappers/Sirene INSEE 3.11 avec repli Open Data et annonces BODACC DILA v2.1.
# 5.231.20.1: Prise en compte des credentials utilisateur (credentials_var) pour l'authentification optionnelle Sirene/Pappers.  # noqa: E501
# 5.229.1.1: Ajout de l'import httpx manquant pour l'API Sirene.
# 5.228.9.1: Fallback d'import MCPServer (compatibilité MCP 1.x et 2.x).
# 5.226.18.0: Alignement sur le versioning global ECHO.
import json
import logging
import re

import httpx

try:
    from mcp.server import MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer

from core.security import credentials_var

logger = logging.getLogger(__name__)


def register_corporate_tools(mcp: MCPServer):

    @mcp.tool()
    async def search_french_company(query: str) -> str:
        """Recherche une entreprise française (Pappers, Sirene INSEE ou Open Data)."""
        creds = credentials_var.get() or {}
        pappers_key = str(creds.get("pappers_key") or "").strip()
        sirene_key = str(creds.get("sirene_key") or "").strip()

        # Priorité 1 : API Pappers si clé configurée
        if pappers_key:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(
                        "https://api.pappers.fr/v2/recherche",
                        params={"q": query, "par_page": 5},
                        headers={"api-key": pappers_key},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("resultats"):
                            return json.dumps(data["resultats"], ensure_ascii=False)
                        logger.warning("Pappers vide pour %r, repli Open Data.", query)
                    else:
                        logger.warning("Pappers HTTP %s, repli Open Data.", resp.status_code)
            except Exception as exc:
                logger.warning("Erreur Pappers (%s), repli Open Data.", exc)

        # Priorité 2 : API Sirene INSEE v3.11 si clé configurée
        if sirene_key:
            clean = re.sub(r"\s+", "", query or "")
            if clean.isdigit() and len(clean) == 9:
                sirene_params = {"q": f"siren:{clean}", "nombre": 5}
            elif clean.isdigit() and len(clean) == 14:
                sirene_params = {"q": f"siret:{clean}", "nombre": 5}
            else:
                sirene_params = {"q": f'denominationUniteLegale:"{query}"', "nombre": 5}

            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(
                        "https://api.insee.fr/api-sirene/3.11/siret",
                        params=sirene_params,
                        headers={
                            "X-INSEE-Api-Key-Integration": sirene_key,
                            "Accept": "application/json",
                        },
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("etablissements"):
                            return json.dumps(data["etablissements"], ensure_ascii=False)
                        logger.warning("Sirene INSEE vide pour %r, repli Open Data.", query)
                    else:
                        logger.warning("Sirene INSEE HTTP %s, repli Open Data.", resp.status_code)
            except Exception as exc:
                logger.warning("Erreur Sirene INSEE (%s), repli Open Data.", exc)

        # Mode par défaut / repli : API Open Data Recherche Entreprises
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(
                    "https://recherche-entreprises.api.gouv.fr/search",
                    params={"q": query, "per_page": 5},
                )
                response.raise_for_status()
                data = response.json()
                results = data.get("results", [])

                if not results:
                    return json.dumps(
                        [{"status": "not_found", "message": "Aucune entreprise trouvée pour cette requête."}],
                        ensure_ascii=False,
                    )

                return json.dumps(results, ensure_ascii=False)
        except Exception as exc:
            return json.dumps(
                [{"status": "error", "message": f"Échec de l'appel API Entreprises : {str(exc)}"}],
                ensure_ascii=False,
            )

    @mcp.tool()
    async def check_bodacc_announcements(siren: str) -> str:
        """Vérifie les annonces BODACC (Open Data DILA) pour un SIREN donné."""
        clean_siren = re.sub(r"\D", "", siren or "")[:9]
        if len(clean_siren) != 9:
            return json.dumps(
                {"status": "error", "message": "SIREN invalide (9 chiffres attendus)."},
                ensure_ascii=False,
            )

        url = "https://bodacc-datadila.opendatasoft.com/api/explore/v2.1/catalog/datasets/annonces-commerciales/records"
        params = {
            "where": f'registre like "{clean_siren}"',
            "order_by": "dateparution desc",
            "limit": 10,
        }

        try:
            async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
                data = response.json()

            records = data.get("results", [])
            announcements = [
                {
                    "id": r.get("id"),
                    "dateparution": r.get("dateparution"),
                    "familleavis_lib": r.get("familleavis_lib"),
                    "typeavis_lib": r.get("typeavis_lib"),
                    "commercant": r.get("commercant"),
                    "ville": r.get("ville"),
                    "tribunal": r.get("tribunal"),
                    "jugement": r.get("jugement"),
                    "url_complete": r.get("url_complete"),
                }
                for r in records
            ]

            if not announcements:
                return json.dumps(
                    {
                        "status": "no_announcements",
                        "siren": clean_siren,
                        "total_count": 0,
                        "announcements": [],
                    },
                    ensure_ascii=False,
                )

            return json.dumps(
                {
                    "status": "found",
                    "siren": clean_siren,
                    "total_count": data.get("total_count", len(announcements)),
                    "announcements": announcements,
                },
                ensure_ascii=False,
            )
        except Exception as exc:
            return json.dumps(
                {
                    "status": "error",
                    "siren": clean_siren,
                    "message": f"Échec de l'appel Open Data BODACC : {str(exc)}",
                },
                ensure_ascii=False,
            )
