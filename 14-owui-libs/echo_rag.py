# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO RAG & Embeddings
author: Wilfried BARNAVON
version: 6.65.2.1
description: Primitives Qdrant et génération d'embeddings Harrier-OSS pour la mémoire vectorisée de session et les méta-artéfacts.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.2.1: Mutualisation des appels HTTP Qdrant sur echo_http.get_internal_http_client() avec timeouts par requête.
# 6.52.9.1: Ajout de group_id (phx_*) au payload Qdrant dans index_text_in_ephemeral_rag pour le partage en lecture intra-Phalange.
# 6.51.3.1: Extraction initiale depuis echo_gemini_client.py (primitives Qdrant et embeddings Harrier-OSS).
import asyncio
import time
import uuid
import weakref
from typing import Any, Dict, List, Literal, Optional

import httpx

from echo_http import _get_global_client, get_internal_http_client
from echo_session_gc import build_session_rag_point_id
from echo_constants import (
    COLLECTION_META_ARTIFACTS,
    COLLECTION_SESSION_RAG,
    ECHO_EMBEDDING_URL,
    ECHO_QDRANT_URL,
    ECHO_SESSION_RAG_CHUNK_SIZE,
    ECHO_SUBAGENT_CONTEXT,
    EMBEDDING_DIM,
    MODEL_EMBEDDING,
    SESSION_RAG_CONVERSATION_SOURCE_ID,
)

_SESSION_RAG_ENSURED_BASES: set[str] = set()
_SESSION_RAG_INDEX_FIELDS: tuple[str, ...] = ("user_id", "chat_id", "source_id", "message_id")
_META_ARTIFACTS_ENSURED_BASES: set[str] = set()
_META_ARTIFACTS_INDEX_SPECS: tuple[tuple[str, str], ...] = (
    ("user_id", "keyword"),
    ("artifact_name", "keyword"),
    ("memory_importance", "integer"),
    ("timestamp", "integer"),
)

_QDRANT_INIT_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)


def _get_qdrant_init_lock(lock_key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _QDRANT_INIT_LOCKS.setdefault(loop, {})
    lock = per_loop.get(lock_key)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[lock_key] = lock
    return lock


async def _ensure_qdrant_collection(
    client: httpx.AsyncClient,
    collection_name: str,
    index_specs: tuple[tuple[str, str], ...],
    ensured_bases: set[str],
    qdrant_base: Optional[str] = None,
) -> tuple[bool, str]:
    """Garantit de manière thread/task-safe l'existence d'une collection Qdrant et de ses index payload."""
    base = (qdrant_base or ECHO_QDRANT_URL).rstrip("/")
    if base in ensured_bases:
        return True, ""

    async with _get_qdrant_init_lock(f"{collection_name}:{base}"):
        if base in ensured_bases:
            return True, ""

        try:
            coll_check = await client.get(f"{base}/collections/{collection_name}")
            if coll_check.status_code == 404:
                cr = await client.put(
                    f"{base}/collections/{collection_name}",
                    json={"vectors": {"size": EMBEDDING_DIM, "distance": "Cosine"}},
                )
                if cr.status_code not in (200, 201, 409):
                    return False, f"Échec création collection Qdrant : HTTP {cr.status_code}"
            elif coll_check.status_code != 200:
                return False, f"Échec vérification collection Qdrant : HTTP {coll_check.status_code}"

            for field_name, field_schema in index_specs:
                idx_resp = await client.put(
                    f"{base}/collections/{collection_name}/index?wait=true",
                    json={"field_name": field_name, "field_schema": field_schema},
                )
                if idx_resp.status_code not in (200, 201):
                    return False, f"Échec création index Qdrant ({field_name}) : HTTP {idx_resp.status_code}"

            ensured_bases.add(base)
            return True, ""
        except Exception as exc:
            return False, str(exc)


async def ensure_session_rag_collection(
    client: httpx.AsyncClient,
    qdrant_base: Optional[str] = None,
) -> tuple[bool, str]:
    """Garantit l'existence de la collection Session RAG et de ses index payload keyword."""
    return await _ensure_qdrant_collection(
        client,
        COLLECTION_SESSION_RAG,
        tuple((f, "keyword") for f in _SESSION_RAG_INDEX_FIELDS),
        _SESSION_RAG_ENSURED_BASES,
        qdrant_base=qdrant_base,
    )


async def ensure_meta_artifacts_collection(
    client: httpx.AsyncClient,
    qdrant_base: Optional[str] = None,
) -> tuple[bool, str]:
    """Garantit l'existence de la collection Meta-Artifacts et de ses index payload."""
    return await _ensure_qdrant_collection(
        client,
        COLLECTION_META_ARTIFACTS,
        _META_ARTIFACTS_INDEX_SPECS,
        _META_ARTIFACTS_ENSURED_BASES,
        qdrant_base=qdrant_base,
    )


async def clone_file_rag_points_to_chat(
    user_id: str,
    file_id: str,
    target_chat_id: str,
    qdrant_base: Optional[str] = None,
) -> int:
    """Clone les points Qdrant d'un fichier déjà vectorisé vers un nouveau chat_id sans ré-embedding."""
    if not user_id or not file_id or not target_chat_id:
        return 0
    base = (qdrant_base or ECHO_QDRANT_URL).rstrip("/")
    seen_chunks: set = set()
    cloned_points: List[dict] = []
    next_offset = None
    now_ts = int(time.time())
    scroll_filter = {
        "must": [
            {"key": "user_id", "match": {"value": user_id}},
            {"key": "source_id", "match": {"value": file_id}},
        ]
    }

    try:
        client = get_internal_http_client()
        while True:
            scroll_payload: Dict[str, Any] = {
                "filter": scroll_filter,
                "limit": 64,
                "with_payload": True,
                "with_vector": True,
            }
            if next_offset is not None:
                scroll_payload["offset"] = next_offset

            resp = await client.post(
                f"{base}/collections/{COLLECTION_SESSION_RAG}/points/scroll",
                json=scroll_payload,
                timeout=30.0,
            )
            if resp.status_code == 404 or resp.status_code != 200:
                return 0

            result = resp.json().get("result") or {}
            records = result.get("points") or []
            for rec in records:
                vector = rec.get("vector")
                if not vector:
                    continue
                pl = rec.get("payload") or {}
                if pl.get("chunk_index") is not None:
                    idx_or_key = str(pl.get("chunk_index"))
                    chunk_key: Any = ("idx", idx_or_key)
                else:
                    lines_range = pl.get("lines_range")
                    lr_key = tuple(lines_range) if isinstance(lines_range, list) else lines_range
                    chunk_key = ("txt", lr_key, pl.get("text"))
                    idx_or_key = f"seq_{len(seen_chunks)}"
                if chunk_key in seen_chunks:
                    continue
                seen_chunks.add(chunk_key)

                point_id = str(
                    uuid.uuid5(uuid.NAMESPACE_DNS, f"{user_id}_{target_chat_id}_{file_id}_{idx_or_key}")
                )
                payload = {
                    **pl,
                    "user_id": user_id,
                    "chat_id": target_chat_id,
                    "source_id": file_id,
                    "timestamp": now_ts,
                }
                cloned_points.append({
                    "id": point_id,
                    "vector": vector,
                    "payload": payload,
                })

            next_offset = result.get("next_page_offset")
            if next_offset is None or not records:
                break

        if not cloned_points:
            return 0

        ok, _ = await ensure_session_rag_collection(client, base)
        if not ok:
            return 0

        total_cloned = 0
        for i in range(0, len(cloned_points), 64):
            batch = cloned_points[i:i + 64]
            up_resp = await client.put(
                f"{base}/collections/{COLLECTION_SESSION_RAG}/points?wait=true",
                json={"points": batch},
                timeout=30.0,
            )
            if up_resp.status_code not in (200, 206):
                if up_resp.status_code == 404:
                    _SESSION_RAG_ENSURED_BASES.discard(base)
                return total_cloned
            total_cloned += len(batch)
        return total_cloned
    except Exception:
        return 0


def delete_file_rag_points_sync(
    user_id: str,
    file_id: str,
    qdrant_base: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> bool:
    """Supprime de manière synchrone tous les points Qdrant associés à un fichier utilisateur."""
    if not user_id or not file_id:
        return False
    base = (qdrant_base or ECHO_QDRANT_URL).rstrip("/")
    must_conditions = [
        {"key": "user_id", "match": {"value": user_id}},
        {"key": "source_id", "match": {"value": file_id}},
    ]
    if chat_id:
        must_conditions.append({"key": "chat_id", "match": {"value": chat_id}})
    try:
        resp = httpx.post(
            f"{base}/collections/{COLLECTION_SESSION_RAG}/points/delete?wait=true",
            json={
                "filter": {
                    "must": must_conditions
                }
            },
            timeout=5.0,
        )
        return resp.status_code in (200, 404)
    except Exception:
        return False


async def generate_embedding(
    text: str,
    task_type: Literal["query", "document"],
    __user__: dict,
    __metadata__: dict,
    title: str = None,
    max_retries: int = 1,
) -> List[float]:
    """
    Génère un vecteur d'embedding via Harrier-OSS (Local).
    Zéro donnée sortante (infrastructure auto-hébergée).
    Retry intégré (1 retry, 2s backoff) pour absorber les indisponibilités transitoires.
    """
    if not isinstance(text, str) or not text.strip():
        return []

    payload = {
        "model": MODEL_EMBEDDING,
        "input": text,
    }

    headers = {}
    if __user__ and "id" in __user__:
        headers["X-OpenWebUI-User-Id"] = str(__user__["id"])

    last_error = None
    for attempt in range(max_retries + 1):
        try:
            client = await _get_global_client()
            resp = await client.post(
                f"{ECHO_EMBEDDING_URL}/embeddings",
                headers=headers,
                json=payload,
                timeout=300.0,
            )

            if resp.status_code == 200:
                data = resp.json()
                embeddings = data.get("data", [])
                if embeddings:
                    return embeddings[0].get("embedding", [])
                # Réponse 200 mais pas d'embeddings → pas de retry (réponse valide)
                return []
            else:
                last_error = f"HTTP {resp.status_code} - {resp.text[:100]}"
                print(f"[EchoGemini] ⚠️ Échec Embedding Local : {last_error}")
        except Exception as e:
            last_error = str(e)
            print(f"[EchoGemini] ⚠️ Embedding Local tentative {attempt + 1}/{max_retries + 1} : {last_error}")

        # Retry avec backoff (sauf dernière tentative)
        if attempt < max_retries:
            await asyncio.sleep(2 * (attempt + 1))

    print(f"[EchoGemini] ❌ Embedding Local échoué après {max_retries + 1} tentatives : {last_error}")
    return []


async def index_text_in_ephemeral_rag(
    distillate: str,
    source_id: str,
    uid: str,
    chat_id: str,
    __user__: dict,
    __metadata__: dict,
    max_chunk: Optional[int] = None,
    timeout: int = 180,
    unique_seed: Optional[str] = None,
) -> tuple:
    """
    Factorise le pipeline chunk → embed → upsert Qdrant pour la Mémoire Vectorisée de Session.

    Découpe `distillate` (markdown structuré) en chunks sémantiques (~400 tokens Harrier-OSS)
    basés sur les séparateurs de paragraphes \\n\\n, avec recouvrement entre chunks contigus
    pour éviter la perte de contexte aux jointures.

    Retourne (nb_points_indexés: int, message_erreur: str).
    0 points indique un échec total (embedding worker indisponible ou Qdrant KO).
    """
    qdrant_base = ECHO_QDRANT_URL

    if max_chunk is None:
        max_chunk = ECHO_SESSION_RAG_CHUNK_SIZE

    # --- 1. CHUNKING PAR PARAGRAPHES SÉMANTIQUES ---
    raw_paragraphs = [p.strip() for p in distillate.split("\n\n") if p.strip()]

    merged = []
    current = ""
    for para in raw_paragraphs:
        if len(current) + len(para) + 2 <= max_chunk:
            current = (current + "\n\n" + para).strip() if current else para
        else:
            if current:
                merged.append(current)
            # Paragraphe supra-limite : découpe sur frontière de phrase
            if len(para) > max_chunk:
                for sentence in para.replace(". ", ".\n").replace("! ", "!\n").replace("? ", "?\n").split("\n"):
                    sentence = sentence.strip()
                    if not sentence:
                        continue
                    if len(current) + len(sentence) + 1 <= max_chunk:
                        current = (current + " " + sentence).strip() if current else sentence
                    else:
                        if current:
                            merged.append(current)
                        if len(sentence) > max_chunk:
                            merged.append(sentence[:max_chunk])
                            current = sentence[max_chunk:]
                        else:
                            current = sentence
            else:
                current = para
    if current:
        merged.append(current)

    # --- 2. RECOUVREMENT (évite la perte de contexte aux jointures) ---
    if len(merged) > 1:
        overlapped = [merged[0]]
        for i in range(1, len(merged)):
            prev_last = merged[i - 1][-150:]
            overlap_text = prev_last + "\n\n" + merged[i]
            if len(overlap_text) > max_chunk * 1.5:
                overlap_text = overlap_text[:int(max_chunk * 1.5)]
            overlapped.append(overlap_text)
        chunks = overlapped
    else:
        chunks = merged if merged else [distillate[:max_chunk]]

    # --- 3. CRÉATION CONDITIONNELLE DE LA COLLECTION ---
    points = []
    try:
        client = get_internal_http_client()
        ok, err = await ensure_session_rag_collection(client, qdrant_base)
        if not ok:
            return 0, err

        # --- 4. GÉNÉRATION DES EMBEDDINGS ET CONSTRUCTION DES POINTS ---
        sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
        active_sub_sid = sub_ctx.get("sub_sid") if (sub_ctx and sub_ctx.get("is_subagent")) else None
        raw_group_id = (
            str(sub_ctx.get("group_id") or "")
            if (sub_ctx and sub_ctx.get("is_subagent"))
            else ""
        )
        active_group_id = raw_group_id if raw_group_id.startswith("phx_") else None
        for i, chunk in enumerate(chunks):
            vector = await generate_embedding(
                chunk, "document", __user__, __metadata__, title=source_id
            )
            if vector:
                point_id = build_session_rag_point_id(
                    uid,
                    chat_id,
                    source_id,
                    i,
                    unique_seed=unique_seed,
                    sub_sid=active_sub_sid,
                )

                payload_data = {
                    "user_id": uid,
                    "chat_id": chat_id,
                    "source_id": source_id,
                    "text": chunk,
                    "timestamp": int(time.time()),
                }
                if active_sub_sid:
                    payload_data["sub_sid"] = active_sub_sid
                if active_group_id:
                    payload_data["group_id"] = active_group_id
                if unique_seed and source_id == SESSION_RAG_CONVERSATION_SOURCE_ID:
                    payload_data["message_id"] = str(unique_seed)

                points.append({
                    "id": point_id,
                    "vector": vector,
                    "payload": payload_data,
                })

        if not points:
            return 0, "Aucun embedding généré (worker d'embedding indisponible ?)"

        # --- 5. UPSERT ADDITIF (non destructif) ---
        upsert_resp = await client.put(
            f"{qdrant_base}/collections/{COLLECTION_SESSION_RAG}/points",
            json={"points": points},
            timeout=timeout,
        )
        if upsert_resp.status_code not in (200, 206):
            if upsert_resp.status_code == 404:
                _SESSION_RAG_ENSURED_BASES.discard(qdrant_base.rstrip("/"))
            return 0, f"Erreur Qdrant upsert : HTTP {upsert_resp.status_code} — {upsert_resp.text[:100]}"

    except Exception as e:
        return 0, str(e)

    return len(points), ""
