# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 008 - Ré-indexation des point_id Qdrant des Méta-Artéfacts
author: Wilfried BARNAVON
version: 6.46.1.1
description: Ré-indexe (re-keying sans perte ni ré-embedding) les points de
             `echo_meta_artifacts` dont le `point_id` diverge de
             `build_meta_artifact_point_id(user_id, memory_id)`, avec upsert
             préalable des points conformes, conservation des vecteurs et
             déduplication par timestamp sur collision.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.46.1.1: Ré-indexation idempotente des point_id Qdrant désynchronisés dans echo_meta_artifacts.

import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any

try:
    from echo_constants import (
        COLLECTION_META_ARTIFACTS,
        ECHO_QDRANT_URL,
        build_meta_artifact_point_id,
    )
except ImportError:
    COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
    ECHO_QDRANT_URL = os.getenv("ECHO_QDRANT_URL", "http://echo-qdrant:6333")

    def build_meta_artifact_point_id(user_id: str, memory_id: str) -> str:
        """Génère l'UUIDv5 Qdrant déterministe scopé par utilisateur et memory_id."""
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{user_id}_{memory_id}"))

_SCROLL_LIMIT = 200
_BATCH_SIZE = 100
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


def _parse_timestamp(value: Any) -> int:
    """Normalise un timestamp de payload en entier (0 si absent ou invalide)."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _empty_report(
    dry_run: bool,
    *,
    skipped: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    """Construit un rapport initialisé avec compteurs à zéro."""
    report: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "skipped": skipped,
        "points_scanned": 0,
        "points_mismatched": 0,
        "points_rekeyed": 0,
        "collisions_deduped": 0,
        "points_deleted": 0,
        "points_skipped_invalid": 0,
    }
    if reason is not None:
        report["reason"] = reason
    return report


def run(dry_run: bool = True) -> dict[str, Any]:
    """Ré-indexe les points `echo_meta_artifacts` sur leur UUIDv5 canonique."""
    base_url = (
        os.environ.get("ECHO_QDRANT_URL") or str(ECHO_QDRANT_URL)
    ).rstrip("/")
    col_url = f"{base_url}/collections/{COLLECTION_META_ARTIFACTS}"

    try:
        status, _ = _qdrant_request(col_url, method="GET")
    except _QdrantNetworkError:
        if dry_run:
            return _empty_report(True, skipped=True, reason="qdrant_unreachable")
        raise

    if status == 404:
        return _empty_report(dry_run, skipped=True, reason="collection_not_found")

    scroll_url = f"{col_url}/points/scroll"
    upsert_url = f"{col_url}/points?wait=true"
    delete_url = f"{col_url}/points/delete?wait=true"

    points_scanned = 0
    points_skipped_invalid = 0
    canonical_ts: dict[str, int] = {}
    mismatched_by_expected: dict[str, list[dict[str, Any]]] = {}
    next_offset: Any = None

    while True:
        scroll_body: dict[str, Any] = {
            "limit": _SCROLL_LIMIT,
            "with_payload": True,
            "with_vector": True,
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
            payload = pt.get("payload") or {}
            vector = pt.get("vector")
            uid = str(payload.get("user_id") or "").strip()
            mid = str(payload.get("memory_id") or "").strip()

            if pt_id is None or not uid or not mid or vector is None:
                points_skipped_invalid += 1
                continue

            expected_id = build_meta_artifact_point_id(uid, mid)
            ts = _parse_timestamp(payload.get("timestamp"))
            if str(pt_id) == expected_id:
                canonical_ts[expected_id] = ts
            else:
                mismatched_by_expected.setdefault(expected_id, []).append(
                    {
                        "old_id": pt_id,
                        "expected_id": expected_id,
                        "vector": vector,
                        "payload": payload,
                        "ts": ts,
                    }
                )

        next_offset = result.get("next_page_offset")
        if next_offset is None:
            break

    points_mismatched = sum(len(v) for v in mismatched_by_expected.values())
    collisions_deduped = 0
    points_to_upsert: list[dict[str, Any]] = []
    ids_to_delete: list[Any] = []

    for expected_id, cands in mismatched_by_expected.items():
        best = max(cands, key=lambda c: (c["ts"], str(c["old_id"])))
        if expected_id in canonical_ts:
            collisions_deduped += len(cands)
            if best["ts"] > canonical_ts[expected_id]:
                points_to_upsert.append(
                    {
                        "id": expected_id,
                        "vector": best["vector"],
                        "payload": best["payload"],
                    }
                )
        else:
            collisions_deduped += len(cands) - 1
            points_to_upsert.append(
                {
                    "id": expected_id,
                    "vector": best["vector"],
                    "payload": best["payload"],
                }
            )
        ids_to_delete.extend(c["old_id"] for c in cands)

    points_rekeyed = 0
    points_deleted = 0

    if not dry_run:
        # Étape A : insertion sous l'ID canonique avant suppression des anciens points
        for start in range(0, len(points_to_upsert), _BATCH_SIZE):
            batch = points_to_upsert[start:start + _BATCH_SIZE]
            _qdrant_request(
                upsert_url,
                method="PUT",
                payload={"points": batch},
            )
            points_rekeyed += len(batch)

        # Étape B : purge des anciens points uniquement après succès complet de l'étape A
        for start in range(0, len(ids_to_delete), _BATCH_SIZE):
            batch = ids_to_delete[start:start + _BATCH_SIZE]
            _qdrant_request(
                delete_url,
                method="POST",
                payload={"points": batch},
            )
            points_deleted += len(batch)

    return {
        "dry_run": bool(dry_run),
        "skipped": False,
        "points_scanned": points_scanned,
        "points_mismatched": points_mismatched,
        "points_rekeyed": points_rekeyed,
        "collisions_deduped": collisions_deduped,
        "points_deleted": points_deleted,
        "points_skipped_invalid": points_skipped_invalid,
    }
