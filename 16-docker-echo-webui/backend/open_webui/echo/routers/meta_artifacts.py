# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Native Meta-Artifacts Router
author: Wilfried BARNAVON
version: 6.45.3.1
description: Routeur souverain FastAPI pour la gestion CRUD des Méta-Artéfacts Qdrant (/echo/v1/meta-artifacts).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.45.3.1: Support des 3 registres (PACP / PRAC / Styles), comptage global en 1 scroll (pacp, prac, styles, axioms), délégation ensure_meta_artifacts_collection / build_meta_artifact_point_id / normalize_meta_memory_id et préservation de chat_id.
# 6.37.0.2: Localisation i18n des erreurs HTTP et importance_label (niveaux 1..5) via resolve_api_lang(request, user).  # noqa: E501
# 6.37.0.1: Normalisation des identifiants canoniques META_ARTIFACT_* (alignment_profile, learning_hypotheses).
# 6.21.9.1: Réutilisation de echo_http._get_global_client() et pagination complète du scroll Qdrant par lots de 500 via next_page_offset.
# 6.2.0.1: Routeur souverain /echo/v1/meta-artifacts (CRUD, promotion Axiome et vectorisation Qdrant PACP/PRAC).

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
try:
    from fastapi import Request
except ImportError:
    Request = Any  # type: ignore[misc,assignment]
from pydantic import BaseModel, Field

from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.utils.auth import get_verified_user

ensure_echo_sys_path()
try:
    from echo_constants import (  # type: ignore  # noqa: F401
        COLLECTION_META_ARTIFACTS,
        ECHO_QDRANT_URL,
        MEMORY_IMPORTANCE_LABELS,
        MEMORY_IMPORTANCE_WEIGHTS,
        META_ARTIFACT_ALIGNMENT_PROFILE,
        META_ARTIFACT_LEARNING_HYPOTHESES,
        META_ARTIFACT_NAMES,
        META_ARTIFACT_WRITING_STYLES,
        META_MEMORY_ID_RE,
        build_meta_artifact_point_id,
        normalize_meta_memory_id,
    )
    from echo_gemini_client import EchoGeminiClient  # type: ignore
    from echo_http import _get_global_client  # type: ignore
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
except ImportError:
    # Fallback d'import pour l'exécution hors conteneur (ex: tests locaux Windows)
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import (  # type: ignore  # noqa: F401
        COLLECTION_META_ARTIFACTS,
        ECHO_QDRANT_URL,
        MEMORY_IMPORTANCE_LABELS,
        MEMORY_IMPORTANCE_WEIGHTS,
        META_ARTIFACT_ALIGNMENT_PROFILE,
        META_ARTIFACT_LEARNING_HYPOTHESES,
        META_ARTIFACT_NAMES,
        META_ARTIFACT_WRITING_STYLES,
        META_MEMORY_ID_RE,
        build_meta_artifact_point_id,
        normalize_meta_memory_id,
    )
    from echo_gemini_client import EchoGeminiClient  # type: ignore
    from echo_http import _get_global_client  # type: ignore
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )

try:
    from open_webui.echo.http_utils import resolve_api_lang  # type: ignore
except ImportError:
    def resolve_api_lang(request: Any = None, user: Any = None) -> str:
        if request is not None:
            cookies = getattr(request, "cookies", None) or {}
            headers = getattr(request, "headers", None) or {}
            cookie_val = cookies.get(ECHO_LOCALE_COOKIE_NAME) if hasattr(cookies, "get") else None
            has_cookie = isinstance(cookie_val, str) and bool(cookie_val.strip())
            has_accept = hasattr(headers, "items") and any(
                isinstance(k, str) and k.lower() == "accept-language" and isinstance(v, str) and v.strip()
                for k, v in headers.items()
            )
            if has_cookie or has_accept:
                return resolve_request_lang(headers, cookies)
        uid = getattr(user, "id", None) if user is not None else None
        if uid is None and isinstance(user, dict):
            uid = user.get("id")
        if uid:
            bcp47, _ = resolve_user_locale_tz(str(uid), None)
            return normalize_lang(bcp47)
        return normalize_lang(get_default_locale())

log = logging.getLogger(__name__)

router = APIRouter()

_MEMORY_ID_RE = META_MEMORY_ID_RE
_VALID_ARTIFACT_NAMES = META_ARTIFACT_NAMES


class CreateMetaArtifactPayload(BaseModel):
    memory_id: Optional[str] = None
    summary: str
    artifact_name: str = META_ARTIFACT_ALIGNMENT_PROFILE
    memory_importance: int = Field(default=3, ge=1, le=5)
    tags: list[str] = Field(default_factory=list)
    preserve_max_importance: bool = True


class UpdateMetaArtifactPayload(BaseModel):
    summary: Optional[str] = None
    artifact_name: Optional[str] = None
    memory_importance: Optional[int] = Field(default=None, ge=1, le=5)
    tags: Optional[list[str]] = None


def _importance_label(level: int, lang: Optional[str]) -> str:
    """Retourne le libellé localisé d'un niveau d'importance (1..5)."""
    if level == 1:
        return t("echo.be.meta.importance_1", lang)
    if level == 2:
        return t("echo.be.meta.importance_2", lang)
    if level == 3:
        return t("echo.be.meta.importance_3", lang)
    if level == 4:
        return t("echo.be.meta.importance_4", lang)
    if level == 5:
        return t("echo.be.meta.importance_5", lang)
    return str(level)


async def _ensure_meta_collection(
    client: httpx.AsyncClient,
    lang: Optional[str] = None,
) -> None:
    """Vérifie l'existence de la collection Qdrant des méta-artéfacts et de ses index."""
    ok, err = await EchoGeminiClient.ensure_meta_artifacts_collection(client)
    if not ok:
        log.warning("Impossible de vérifier/initialiser la collection Qdrant: %s", err)
        raise HTTPException(
            status_code=503,
            detail=t("echo.be.meta.qdrant_unavailable", lang),
        )


async def _generate_vector(
    user_id: str,
    summary: str,
    memory_id: str,
    lang: Optional[str] = None,
) -> list[float]:
    """Vectorise le résumé du méta-artéfact via EchoGeminiClient."""
    try:
        vec = await EchoGeminiClient.generate_embedding(
            summary, "document", {"id": user_id}, {}, title=memory_id
        )
        if vec and isinstance(vec, list):
            return vec
    except Exception as e:
        log.error("Erreur lors de la vectorisation du méta-artéfact: %s", e)
    raise HTTPException(
        status_code=503,
        detail=t("echo.be.meta.embedding_unavailable", lang),
    )


@router.get("/")
async def list_meta_artifacts(
    artifact_name: Optional[str] = Query(default=None),
    importance: Optional[int] = Query(default=None, ge=1, le=5),
    tag: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    request: Request = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    """Liste et filtre les méta-artéfacts (PACP / PRAC / Styles) stockés dans Qdrant pour l'utilisateur."""
    lang = resolve_api_lang(request, user)
    client = await _get_global_client()
    await _ensure_meta_collection(client, lang=lang)

    scroll_filter: dict[str, Any] = {
        "must": [{"key": "user_id", "match": {"value": user.id}}]
    }

    raw_points: list[dict[str, Any]] = []
    next_offset: Any = None
    while True:
        scroll_body: dict[str, Any] = {
            "filter": scroll_filter,
            "limit": 500,
            "with_payload": True,
            "with_vector": False,
        }
        if next_offset is not None:
            scroll_body["offset"] = next_offset
        try:
            resp = await client.post(
                f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/scroll",
                json=scroll_body,
                timeout=10.0,
            )
        except httpx.RequestError as e:
            log.error("Échec de connexion à Qdrant lors du scroll: %s", e)
            raise HTTPException(
                status_code=503,
                detail=t("echo.be.meta.qdrant_unavailable", lang),
            )

        if resp.status_code != 200:
            raise HTTPException(
                status_code=resp.status_code,
                detail=t("echo.be.meta.qdrant_error", lang, detail=resp.text),
            )

        data = resp.json().get("result", {})
        batch = data.get("points", [])
        raw_points.extend(batch)
        next_offset = data.get("next_page_offset")
        if next_offset is None or not batch:
            break

    items: list[dict[str, Any]] = []
    pacp_count = 0
    prac_count = 0
    styles_count = 0
    axioms_count = 0

    q_lower = q.strip().lower() if q else None
    tag_lower = tag.strip().lower() if tag else None

    for pt in raw_points:
        payload = pt.get("payload") or {}
        if payload.get("user_id") != user.id:
            continue

        item_art_name = payload.get("artifact_name", "")
        item_imp = int(payload.get("memory_importance", 1))

        if item_art_name == META_ARTIFACT_ALIGNMENT_PROFILE:
            pacp_count += 1
        elif item_art_name == META_ARTIFACT_LEARNING_HYPOTHESES:
            prac_count += 1
        elif item_art_name == META_ARTIFACT_WRITING_STYLES:
            styles_count += 1

        if item_imp == 5:
            axioms_count += 1

        # Application des filtres mémoires optionnels
        if artifact_name and artifact_name in _VALID_ARTIFACT_NAMES and item_art_name != artifact_name:
            continue

        if importance is not None and item_imp != importance:
            continue

        item_tags = [str(t) for t in payload.get("tags", [])]
        if tag_lower and not any(tag_lower == t.lower() for t in item_tags):
            continue

        if q_lower:
            m_id = str(payload.get("memory_id", "")).lower()
            summ = str(payload.get("summary", "")).lower()
            tag_match = any(q_lower in t.lower() for t in item_tags)
            if q_lower not in m_id and q_lower not in summ and not tag_match:
                continue

        items.append({
            "id": pt.get("id"),
            "memory_id": payload.get("memory_id"),
            "summary": payload.get("summary", ""),
            "artifact_name": item_art_name,
            "memory_importance": item_imp,
            "importance_label": _importance_label(item_imp, lang),
            "tags": item_tags,
            "timestamp": payload.get("timestamp", 0),
            "user_id": user.id,
        })

    # Tri décroissant : importance d'abord (5 -> 1), puis timestamp le plus récent
    items.sort(key=lambda x: (x["memory_importance"], x["timestamp"]), reverse=True)

    return {
        "items": items,
        "total": len(items),
        "counts": {
            "pacp": pacp_count,
            "prac": prac_count,
            "styles": styles_count,
            "axioms": axioms_count,
        },
    }


@router.post("/")
async def create_meta_artifact(
    payload: CreateMetaArtifactPayload,
    request: Request = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    """Crée ou met à jour un méta-artéfact avec vectorisation automatique."""
    lang = resolve_api_lang(request, user)
    if payload.artifact_name not in _VALID_ARTIFACT_NAMES:
        raise HTTPException(
            status_code=400,
            detail=t(
                "echo.be.meta.invalid_artifact_name_allowed",
                lang,
                allowed=", ".join(_VALID_ARTIFACT_NAMES),
            ),
        )

    summary_clean = payload.summary.strip()
    if not summary_clean:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.meta.empty_summary", lang),
        )

    raw_mem_id = (payload.memory_id or "").strip()
    if raw_mem_id:
        if not _MEMORY_ID_RE.match(raw_mem_id):
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.meta.invalid_memory_id", lang),
            )
    else:
        raw_mem_id = normalize_meta_memory_id(
            None,
            artifact_name=payload.artifact_name,
            fallback_text=summary_clean,
        )

    point_id = build_meta_artifact_point_id(user.id, raw_mem_id)
    vector = await _generate_vector(user.id, summary_clean, raw_mem_id, lang=lang)

    client = await _get_global_client()
    await _ensure_meta_collection(client, lang=lang)

    final_imp = payload.memory_importance
    existing_chat_id: Optional[str] = None
    if payload.preserve_max_importance:
        try:
            exist_resp = await client.get(
                f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/{point_id}",
                timeout=10.0,
            )
            if exist_resp.status_code == 200:
                exist_data = exist_resp.json().get("result") or {}
                exist_payload = exist_data.get("payload") or {}
                if exist_payload.get("user_id") == user.id:
                    existing_imp = int(exist_payload.get("memory_importance", 1))
                    final_imp = max(final_imp, existing_imp)
                    existing_chat_id = exist_payload.get("chat_id")
        except Exception:
            pass

    point_record = {
        "user_id": user.id,
        "memory_id": raw_mem_id,
        "summary": summary_clean,
        "artifact_name": payload.artifact_name,
        "memory_importance": final_imp,
        "tags": payload.tags,
        "chat_id": existing_chat_id or "manual",
        "timestamp": int(time.time()),
    }

    try:
        upsert_resp = await client.put(
            f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points",
            json={"points": [{"id": point_id, "vector": vector, "payload": point_record}]},
            timeout=10.0,
        )
    except httpx.RequestError as e:
        log.error("Erreur de connexion à Qdrant lors de l'upsert: %s", e)
        raise HTTPException(
            status_code=503,
            detail=t("echo.be.meta.qdrant_unavailable", lang),
        )

    if upsert_resp.status_code != 200:
        raise HTTPException(
            status_code=upsert_resp.status_code,
            detail=t("echo.be.meta.qdrant_error", lang, detail=upsert_resp.text),
        )

    return {
        "id": point_id,
        "memory_id": raw_mem_id,
        "summary": summary_clean,
        "artifact_name": payload.artifact_name,
        "memory_importance": final_imp,
        "importance_label": _importance_label(final_imp, lang),
        "tags": payload.tags,
        "timestamp": point_record["timestamp"],
        "user_id": user.id,
    }


@router.patch("/{memory_id}")
async def update_meta_artifact(
    memory_id: str,
    payload: UpdateMetaArtifactPayload,
    request: Request = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    """Modifie un méta-artéfact existant (recalcule le vecteur si le résumé change)."""
    lang = resolve_api_lang(request, user)
    if not _MEMORY_ID_RE.match(memory_id):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.meta.invalid_memory_id", lang),
        )

    point_id = build_meta_artifact_point_id(user.id, memory_id)

    client = await _get_global_client()
    await _ensure_meta_collection(client, lang=lang)

    try:
        exist_resp = await client.get(
            f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/{point_id}",
            timeout=10.0,
        )
    except httpx.RequestError as e:
        log.error("Échec de connexion à Qdrant: %s", e)
        raise HTTPException(
            status_code=503,
            detail=t("echo.be.meta.qdrant_unavailable", lang),
        )

    if exist_resp.status_code != 200:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.meta.not_found", lang),
        )

    point_data = exist_resp.json().get("result") or {}
    existing_payload = point_data.get("payload") or {}

    if existing_payload.get("user_id") != user.id:
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.meta.access_denied", lang),
        )

    current_summary = existing_payload.get("summary", "")
    new_summary = payload.summary.strip() if payload.summary is not None else current_summary
    if not new_summary:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.meta.empty_summary", lang),
        )

    new_art_name = payload.artifact_name or existing_payload.get("artifact_name", META_ARTIFACT_ALIGNMENT_PROFILE)
    if new_art_name not in _VALID_ARTIFACT_NAMES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.meta.invalid_artifact_name", lang, name=new_art_name),
        )

    new_imp = payload.memory_importance if payload.memory_importance is not None else int(
        existing_payload.get("memory_importance", 1)
    )
    new_tags = payload.tags if payload.tags is not None else existing_payload.get("tags", [])

    updated_payload = {
        "user_id": user.id,
        "memory_id": memory_id,
        "summary": new_summary,
        "artifact_name": new_art_name,
        "memory_importance": new_imp,
        "tags": new_tags,
        "chat_id": existing_payload.get("chat_id") or "manual",
        "timestamp": int(time.time()),
    }

    # Si le résumé a été modifié, on régénère le vecteur
    if new_summary != current_summary:
        vector = await _generate_vector(user.id, new_summary, memory_id, lang=lang)
        upsert_body = {"points": [{"id": point_id, "vector": vector, "payload": updated_payload}]}
        save_resp = await client.put(
            f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points",
            json=upsert_body,
            timeout=10.0,
        )
    else:
        save_resp = await client.post(
            f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/payload",
            json={"payload": updated_payload, "points": [point_id]},
            timeout=10.0,
        )

    if save_resp.status_code != 200:
        raise HTTPException(
            status_code=save_resp.status_code,
            detail=t("echo.be.meta.qdrant_error", lang, detail=save_resp.text),
        )

    return {
        "id": point_id,
        "memory_id": memory_id,
        "summary": new_summary,
        "artifact_name": new_art_name,
        "memory_importance": new_imp,
        "importance_label": _importance_label(new_imp, lang),
        "tags": new_tags,
        "timestamp": updated_payload["timestamp"],
        "user_id": user.id,
    }


@router.post("/{memory_id}/promote")
async def promote_meta_artifact(
    memory_id: str,
    request: Request = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    """Promeut immédiatement un méta-artéfact au rang maximal (5 - Axiome)."""
    lang = resolve_api_lang(request, user)
    if not _MEMORY_ID_RE.match(memory_id):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.meta.invalid_memory_id", lang),
        )

    point_id = build_meta_artifact_point_id(user.id, memory_id)

    client = await _get_global_client()
    await _ensure_meta_collection(client, lang=lang)

    try:
        exist_resp = await client.get(
            f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/{point_id}",
            timeout=10.0,
        )
    except httpx.RequestError as e:
        log.error("Échec de connexion à Qdrant: %s", e)
        raise HTTPException(
            status_code=503,
            detail=t("echo.be.meta.qdrant_unavailable", lang),
        )

    if exist_resp.status_code != 200:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.meta.not_found", lang),
        )

    point_data = exist_resp.json().get("result") or {}
    existing_payload = point_data.get("payload") or {}

    if existing_payload.get("user_id") != user.id:
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.meta.access_denied", lang),
        )

    now_ts = int(time.time())
    promote_resp = await client.post(
        f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/payload",
        json={
            "payload": {
                "memory_importance": 5,
                "timestamp": now_ts,
            },
            "points": [point_id],
        },
        timeout=10.0,
    )

    if promote_resp.status_code != 200:
        raise HTTPException(
            status_code=promote_resp.status_code,
            detail=t("echo.be.meta.qdrant_error", lang, detail=promote_resp.text),
        )

    return {
        "id": point_id,
        "memory_id": memory_id,
        "memory_importance": 5,
        "importance_label": _importance_label(5, lang),
        "timestamp": now_ts,
        "user_id": user.id,
    }


@router.delete("/{memory_id}")
async def delete_meta_artifact(
    memory_id: str,
    request: Request = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    """Supprime un méta-artéfact de la collection Qdrant."""
    lang = resolve_api_lang(request, user)
    if not _MEMORY_ID_RE.match(memory_id):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.meta.invalid_memory_id", lang),
        )

    point_id = build_meta_artifact_point_id(user.id, memory_id)

    client = await _get_global_client()
    await _ensure_meta_collection(client, lang=lang)

    try:
        exist_resp = await client.get(
            f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/{point_id}",
            timeout=10.0,
        )
    except httpx.RequestError as e:
        log.error("Échec de connexion à Qdrant: %s", e)
        raise HTTPException(
            status_code=503,
            detail=t("echo.be.meta.qdrant_unavailable", lang),
        )

    if exist_resp.status_code != 200:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.meta.not_found", lang),
        )

    point_data = exist_resp.json().get("result") or {}
    existing_payload = point_data.get("payload") or {}

    if existing_payload.get("user_id") != user.id:
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.meta.access_denied", lang),
        )

    del_resp = await client.post(
        f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/delete",
        json={"points": [point_id]},
        timeout=10.0,
    )

    if del_resp.status_code != 200:
        raise HTTPException(
            status_code=del_resp.status_code,
            detail=t("echo.be.meta.qdrant_error", lang, detail=del_resp.text),
        )

    return {"deleted": True, "memory_id": memory_id, "id": point_id}
