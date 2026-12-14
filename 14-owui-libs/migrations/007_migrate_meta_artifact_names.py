# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 007 - Normalisation des noms de Méta-Artéfacts Qdrant
author: Wilfried BARNAVON
version: 6.37.0.1
description: Migre les valeurs legacy de artifact_name dans Qdrant
             ("Profil d'Alignement" -> "alignment_profile",
              "Hypothèses d'Apprentissage" -> "learning_hypotheses").
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Normalisation idempotente de artifact_name dans Qdrant.

import json
import os
import urllib.error
import urllib.request
from typing import Any

try:
    from echo_constants import (
        COLLECTION_META_ARTIFACTS,
        ECHO_QDRANT_URL,
        META_ARTIFACT_LEGACY_TO_CANONICAL,
    )
except ImportError:
    COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
    ECHO_QDRANT_URL = os.getenv(
        "ECHO_QDRANT_URL", "http://echo-qdrant:6333"
    )
    META_ARTIFACT_LEGACY_TO_CANONICAL = {
        "Profil d'Alignement": "alignment_profile",
        "Hypothèses d'Apprentissage": "learning_hypotheses",
    }

_SCROLL_LIMIT = 500
_PAYLOAD_BATCH_SIZE = 200
_HTTP_TIMEOUT_SEC = 15.0


class _QdrantNetworkError(RuntimeError):
    """Erreur réseau lors d'un appel Qdrant."""


def _qdrant_request(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Exécute une requête HTTP JSON vers Qdrant et retourne (status, body)."""
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SEC) as resp:
            raw = resp.read().decode("utf-8")
            body = json.loads(raw) if raw else {}
            return resp.status, body if isinstance(body, dict) else {}
    except urllib.error.HTTPError as err:
        raw_err = ""
        try:
            raw_err = err.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        if err.code == 404:
            return 404, {}
        raise RuntimeError(
            f"Erreur HTTP Qdrant {err.code} sur {method} {url}: {raw_err}"
        ) from err
    except urllib.error.URLError as err:
        raise _QdrantNetworkError(
            f"Erreur réseau Qdrant sur {method} {url}: {err.reason}"
        ) from err
    except json.JSONDecodeError as err:
        raise RuntimeError(
            f"Réponse JSON Qdrant invalide sur {method} {url}: {err}"
        ) from err


def run(dry_run: bool = True) -> dict[str, Any]:
    """Migre artifact_name legacy -> canonique dans echo_meta_artifacts."""
    base_url = (
        os.environ.get("ECHO_QDRANT_URL") or str(ECHO_QDRANT_URL)
    ).rstrip("/")
    collection = COLLECTION_META_ARTIFACTS
    col_url = f"{base_url}/collections/{collection}"

    try:
        status, _ = _qdrant_request(col_url, method="GET")
    except _QdrantNetworkError:
        if dry_run:
            return {
                "dry_run": True,
                "skipped": True,
                "reason": "qdrant_unreachable",
                "points_scanned": 0,
                "points_matched": 0,
                "points_updated": 0,
                "by_target": {},
            }
        raise
    if status == 404:
        return {
            "dry_run": bool(dry_run),
            "skipped": True,
            "reason": "collection_not_found",
            "points_scanned": 0,
            "points_matched": 0,
            "points_updated": 0,
            "by_target": {},
        }

    scroll_url = f"{col_url}/points/scroll"
    payload_url = f"{col_url}/points/payload?wait=true"

    points_scanned = 0
    grouped_ids: dict[str, list[Any]] = {}
    next_offset: Any = None

    while True:
        scroll_body: dict[str, Any] = {
            "limit": _SCROLL_LIMIT,
            "with_payload": ["artifact_name"],
            "with_vector": False,
        }
        if next_offset is not None:
            scroll_body["offset"] = next_offset

        _, resp_body = _qdrant_request(
            scroll_url, method="POST", payload=scroll_body
        )
        result = resp_body.get("result") or {}
        points = result.get("points") or []
        if not points:
            break

        for pt in points:
            points_scanned += 1
            pt_id = pt.get("id")
            if pt_id is None:
                continue
            pt_payload = pt.get("payload") or {}
            art_name = pt_payload.get("artifact_name")
            target_name = META_ARTIFACT_LEGACY_TO_CANONICAL.get(art_name)
            if target_name:
                grouped_ids.setdefault(target_name, []).append(pt_id)

        next_offset = result.get("next_page_offset")
        if next_offset is None:
            break

    by_target = {k: len(v) for k, v in grouped_ids.items()}
    points_matched = sum(by_target.values())
    points_updated = 0

    if not dry_run:
        for target_name, ids in grouped_ids.items():
            for start in range(0, len(ids), _PAYLOAD_BATCH_SIZE):
                batch = ids[start:start + _PAYLOAD_BATCH_SIZE]
                _qdrant_request(
                    payload_url,
                    method="POST",
                    payload={
                        "payload": {"artifact_name": target_name},
                        "points": batch,
                    },
                )
                points_updated += len(batch)

    return {
        "dry_run": bool(dry_run),
        "skipped": False,
        "points_scanned": points_scanned,
        "points_matched": points_matched,
        "points_updated": points_updated,
        "by_target": by_target,
    }
