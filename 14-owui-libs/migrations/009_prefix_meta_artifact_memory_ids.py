# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 009 - Préfixage canonique des memory_id des Méta-Artéfacts
author: Wilfried BARNAVON
version: 6.49.2.1
description: Normalise tous les `memory_id` de `echo_meta_artifacts` vers le
             préfixe canonique du registre (`pref_*`, `learn_*`, `style_*`) et
             ré-indexe le `point_id` UUIDv5 sans perte ni ré-embedding, avec
             déduplication par timestamp et conservation de l'importance maximale.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.49.2.1: Migration idempotente des memory_id et point_id Qdrant vers le préfixage canonique par registre.

import json
import os
import re
import unicodedata
import urllib.error
import urllib.request
import uuid
from typing import Any

try:
    from echo_constants import (
        COLLECTION_META_ARTIFACTS,
        ECHO_QDRANT_URL,
        META_ARTIFACT_DEFAULT_PREFIXES,
        META_ARTIFACT_LEGACY_TO_CANONICAL,
        META_MEMORY_ID_RE,
        build_meta_artifact_point_id,
        normalize_meta_memory_id,
    )
except ImportError:
    COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
    ECHO_QDRANT_URL = os.getenv("ECHO_QDRANT_URL", "http://echo-qdrant:6333")
    META_ARTIFACT_DEFAULT_PREFIXES = {
        "alignment_profile": "pref",
        "learning_hypotheses": "learn",
        "writing_styles": "style",
    }
    META_ARTIFACT_LEGACY_TO_CANONICAL = {
        "Profil d'Alignement": "alignment_profile",
        "Hypothèses d'Apprentissage": "learning_hypotheses",
    }
    META_MEMORY_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")

    def build_meta_artifact_point_id(user_id: str, memory_id: str) -> str:
        """Génère l'UUIDv5 Qdrant déterministe scopé par utilisateur et memory_id."""
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{user_id}_{memory_id}"))

    def normalize_meta_memory_id(
        raw_id: str | None,
        artifact_name: str = "alignment_profile",
        fallback_text: str = "",
    ) -> str:
        """Normalise ou génère un memory_id conforme à META_MEMORY_ID_RE sans appel LLM."""
        candidate = (raw_id or "").strip()
        if candidate:
            slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", candidate).strip("_-")[:80]
            if slug and META_MEMORY_ID_RE.match(slug):
                return slug
        prefix = META_ARTIFACT_DEFAULT_PREFIXES.get(artifact_name, "note")
        ascii_fallback = (
            unicodedata.normalize("NFKD", fallback_text or "")
            .encode("ascii", "ignore")
            .decode("ascii")
            .strip()
            .lower()
        )
        raw_base = re.sub(r"[^a-z0-9_-]+", "_", ascii_fallback).strip("_-")
        if len(raw_base) > 36:
            if "_" in raw_base[:37]:
                base = raw_base[:37].rsplit("_", 1)[0].strip("_-")
                if not base:
                    base = raw_base[:36].strip("_-")
            else:
                base = raw_base[:36].strip("_-")
        else:
            base = raw_base
        if base:
            slug = f"{prefix}_{base}"[:80]
            if META_MEMORY_ID_RE.match(slug):
                return slug
        return f"{prefix}_{uuid.uuid4().hex[:8]}"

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


def _parse_importance(value: Any) -> int:
    """Normalise une importance de payload en entier (>= 1)."""
    try:
        val = int(value)
        return max(1, val)
    except (TypeError, ValueError):
        return 1


def _compute_canonical_memory_id(
    raw_mid: str,
    art_name: str,
    expected_prefix: str,
    fallback_text: str,
) -> str:
    """Calcule le memory_id préfixé canonique pour un point de Méta-Artéfact."""
    if (
        raw_mid
        and META_MEMORY_ID_RE.match(raw_mid)
        and raw_mid.startswith(f"{expected_prefix}_")
        and re.search(r"[a-zA-Z0-9]", raw_mid[len(expected_prefix) + 1:])
    ):
        return raw_mid

    stripped = raw_mid
    for other in META_ARTIFACT_DEFAULT_PREFIXES.values():
        if raw_mid.startswith(f"{other}_"):
            stripped = raw_mid[len(other) + 1:]
            break

    ascii_slug = (
        unicodedata.normalize("NFKD", stripped)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", ascii_slug).strip("_-")
    if slug and re.search(r"[a-zA-Z0-9]", slug):
        candidate = f"{expected_prefix}_{slug}"[:80].strip("_-")
        if (
            META_MEMORY_ID_RE.match(candidate)
            and candidate.startswith(f"{expected_prefix}_")
            and re.search(r"[a-zA-Z0-9]", candidate[len(expected_prefix) + 1:])
        ):
            return candidate
    return normalize_meta_memory_id(
        None, artifact_name=art_name, fallback_text=fallback_text
    )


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
        "points_migrated": 0,
        "points_rekeyed": 0,
        "collisions_deduped": 0,
        "points_deleted": 0,
        "points_skipped_invalid": 0,
    }
    if reason is not None:
        report["reason"] = reason
    return report


def run(dry_run: bool = True) -> dict[str, Any]:
    """Normalise les memory_id sur le préfixe canonique et ré-indexe leurs point_id."""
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
    canonical_by_pid: dict[str, dict[str, Any]] = {}
    candidates_by_pid: dict[str, list[dict[str, Any]]] = {}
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
            raw_mid = str(payload.get("memory_id") or "").strip()
            raw_art = str(payload.get("artifact_name") or "").strip()
            art_name = META_ARTIFACT_LEGACY_TO_CANONICAL.get(raw_art, raw_art)
            expected_prefix = META_ARTIFACT_DEFAULT_PREFIXES.get(art_name)

            if pt_id is None or not uid or vector is None or not expected_prefix:
                points_skipped_invalid += 1
                continue

            new_mid = _compute_canonical_memory_id(
                raw_mid,
                art_name,
                expected_prefix,
                str(payload.get("summary") or ""),
            )
            expected_pid = build_meta_artifact_point_id(uid, new_mid)
            ts = _parse_timestamp(payload.get("timestamp"))
            imp = _parse_importance(payload.get("memory_importance"))

            if new_mid == raw_mid and str(pt_id) == expected_pid:
                canonical_by_pid[expected_pid] = {
                    "ts": ts,
                    "imp": imp,
                    "vector": vector,
                    "payload": payload,
                }
            else:
                new_payload = dict(payload)
                new_payload["memory_id"] = new_mid
                new_payload["artifact_name"] = art_name
                candidates_by_pid.setdefault(expected_pid, []).append(
                    {
                        "old_id": pt_id,
                        "expected_pid": expected_pid,
                        "vector": vector,
                        "payload": new_payload,
                        "ts": ts,
                        "imp": imp,
                    }
                )

        next_offset = result.get("next_page_offset")
        if next_offset is None:
            break

    collisions_deduped = 0
    points_to_upsert: list[dict[str, Any]] = []
    upsert_rekeyed_flags: list[bool] = []
    ids_to_delete: list[Any] = []

    for expected_pid, cands in candidates_by_pid.items():
        best = max(cands, key=lambda c: (c["ts"], str(c["old_id"])))
        if expected_pid in canonical_by_pid:
            canon = canonical_by_pid[expected_pid]
            collisions_deduped += len(cands)
            max_imp = max([canon["imp"]] + [c["imp"] for c in cands])
            if best["ts"] > canon["ts"]:
                up_payload = dict(best["payload"])
                up_payload["memory_importance"] = max_imp
                points_to_upsert.append(
                    {
                        "id": expected_pid,
                        "vector": best["vector"],
                        "payload": up_payload,
                    }
                )
                upsert_rekeyed_flags.append(str(best["old_id"]) != expected_pid)
            elif max_imp > canon["imp"]:
                up_payload = dict(canon["payload"])
                up_payload["memory_importance"] = max_imp
                points_to_upsert.append(
                    {
                        "id": expected_pid,
                        "vector": canon["vector"],
                        "payload": up_payload,
                    }
                )
                upsert_rekeyed_flags.append(False)
        else:
            collisions_deduped += len(cands) - 1
            max_imp = max(c["imp"] for c in cands)
            up_payload = dict(best["payload"])
            up_payload["memory_importance"] = max_imp
            points_to_upsert.append(
                {
                    "id": expected_pid,
                    "vector": best["vector"],
                    "payload": up_payload,
                }
            )
            upsert_rekeyed_flags.append(str(best["old_id"]) != expected_pid)

        for c in cands:
            if str(c["old_id"]) != expected_pid:
                ids_to_delete.append(c["old_id"])

    points_migrated = len(points_to_upsert)
    points_rekeyed = sum(1 for flag in upsert_rekeyed_flags if flag)
    points_deleted = 0

    if not dry_run:
        # Étape A : insertion/mise à jour sous l'ID canonique avant suppression des anciens points
        applied_migrated = 0
        applied_rekeyed = 0
        for start in range(0, len(points_to_upsert), _BATCH_SIZE):
            batch = points_to_upsert[start:start + _BATCH_SIZE]
            batch_flags = upsert_rekeyed_flags[start:start + _BATCH_SIZE]
            _qdrant_request(
                upsert_url,
                method="PUT",
                payload={"points": batch},
            )
            applied_migrated += len(batch)
            applied_rekeyed += sum(1 for flag in batch_flags if flag)
        points_migrated = applied_migrated
        points_rekeyed = applied_rekeyed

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
        "points_migrated": points_migrated,
        "points_rekeyed": points_rekeyed,
        "collisions_deduped": collisions_deduped,
        "points_deleted": points_deleted,
        "points_skipped_invalid": points_skipped_invalid,
    }
