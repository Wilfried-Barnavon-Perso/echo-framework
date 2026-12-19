# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo Gemini Client
author: Wilfried BARNAVON
version: 6.50.4.1
description: Client API LLM principal.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.50.4.1: Fusion profonde de imageConfig lors de l'application de gen_config_override dans _prepare_request_context.
# 6.46.0.1: Factorisation de _ensure_qdrant_collection sous verrou asyncio par boucle (tolérance HTTP 409) et garde d'entrée non vide dans generate_embedding.
# 6.45.3.1: Ajout de EchoGeminiClient.ensure_meta_artifacts_collection(client, qdrant_base) avec cache _META_ARTIFACTS_ENSURED_BASES et création des index payload Qdrant.
# 6.43.14.1: Remontée top-level des imports (json sous alias _stdlib_json sans collision orjson) et déduplication.
# 6.43.11.1: Garde is_committed sur stream(), retrait functionCall de _has_irreversible_gemini_output() et logs [ECHO-SSE] sur trames error.
import copy
import codecs
import os
import re
import time
import random
import hashlib
import uuid
import json as _stdlib_json
import orjson as json
import orjson as std_json
import asyncio
import weakref
from datetime import datetime, timedelta, timezone
import httpx
import pybase64 as base64
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, List, Literal, Optional, Type, Union
from pydantic import BaseModel
from echo_auth import EchoAuth
import echo_i18n
from echo_events import EchoEvents
from echo_state_manager import EchoStateManager
from echo_http import _get_global_client, FatalAPIError
from echo_core import clamp_model, split_thought_process
from echo_session_gc import build_session_rag_point_id
from echo_protocol import get_ca_model_id, build_ca_generation_config, normalize_generation_config, normalize_response_schema
from echo_constants import API_SERVICE_TIER_DEFAULT, API_SERVICE_TIER_SETTING_KEY, AUTH_METHOD_OAUTH2, COLLECTION_META_ARTIFACTS, COLLECTION_SESSION_RAG, ECHO_AGY_USER_AGENT, ECHO_AISTUDIO_API_CLIENT, ECHO_API_FATAL_STATUS_CODES, ECHO_API_KEY_RETRIES, ECHO_API_MAX_RETRIES, ECHO_API_PROVIDER_SWITCH_CODES, ECHO_API_RETRYABLE_STATUS_CODES, ECHO_API_TIER_ESCALATION_CODES, ECHO_EMBEDDING_URL, ECHO_ENDPOINT_LOCK_TIMEOUT_MIN, ECHO_GLOBAL_TENANT_PROJECT_ID, ECHO_GOOGLE_RPC_STATUS_TO_HTTP, ECHO_LLM_CALL_TIMEOUT, ECHO_LLM_STREAM_TIMEOUT, ECHO_MODELS_REGISTRY, ECHO_QDRANT_URL, ECHO_RETRY_BASE_DELAY, ECHO_RETRY_JITTER_MAX, ECHO_RETRY_JITTER_MIN, ECHO_RETRY_MULTIPLIER, ECHO_RETRY_SERVER_MAX_WAIT_SEC, ECHO_SAFETY_SETTINGS, ECHO_SESSION_RAG_CHUNK_SIZE, ECHO_SUBAGENT_CONTEXT, ECHO_USER_AGENT, EMBEDDING_DIM, GEMINI_ALLOWED_SCHEMA_KEYS, GOOGLE_API_BASE_URL, GOOGLE_OAUTH_TOKEN_LIFETIME, MODEL_DISTILLATION, MODEL_EMBEDDING, SESSION_RAG_CONVERSATION_SOURCE_ID, build_httpx_timeout, format_google_diag_headers, get_api_service_tier_cascade, get_descending_cascade, get_generation_config, parse_model_thinking_spec, resolve_api_service_tier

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


class PromptBlockedError(FatalAPIError):
    """Erreur levée lorsque l'API d'inférence bloque le prompt en amont (promptFeedback.blockReason)."""

    def __init__(self, block_reason: str, summary: str, raw_message: str = ""):
        super().__init__(summary)
        self.block_reason = block_reason
        self.summary = summary
        self.raw_message = raw_message


def describe_empty_llm_response(
    data: Optional[Dict[str, Any]],
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Diagnostique une réponse API sans texte exploitable avec des libellés agnostiques."""
    if not isinstance(data, dict):
        return {
            "is_prompt_blocked": False,
            "kind": "empty",
            "reason": "EMPTY_RESPONSE",
            "raw_message": "",
            "summary": echo_i18n.t("echo.lib.gemini.empty_response", lang),
        }

    target = data.get("response") if isinstance(data.get("response"), dict) else data
    pf = target.get("promptFeedback") if isinstance(target.get("promptFeedback"), dict) else None
    if not (isinstance(pf, dict) and pf.get("blockReason")):
        pf = data.get("promptFeedback") if isinstance(data.get("promptFeedback"), dict) else None

    if isinstance(pf, dict) and pf.get("blockReason"):
        reason = str(pf.get("blockReason")).strip()
        raw_message = str(pf.get("blockReasonMessage") or "").strip()
        return {
            "is_prompt_blocked": True,
            "kind": "prompt_blocked",
            "reason": reason,
            "raw_message": raw_message,
            "summary": echo_i18n.t(
                "echo.lib.gemini.prompt_blocked", lang, reason=reason
            ),
        }

    candidates = target.get("candidates") if isinstance(target.get("candidates"), list) else data.get("candidates")
    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
        finish_reason = str(candidates[0].get("finishReason") or "").strip()
        if finish_reason and finish_reason != "STOP":
            raw_message = str(candidates[0].get("finishMessage") or "").strip()
            return {
                "is_prompt_blocked": False,
                "kind": "generation_stopped",
                "reason": finish_reason,
                "raw_message": raw_message,
                "summary": echo_i18n.t(
                    "echo.lib.gemini.generation_stopped",
                    lang,
                    reason=finish_reason,
                ),
            }

    return {
        "is_prompt_blocked": False,
        "kind": "empty",
        "reason": "EMPTY_RESPONSE",
        "raw_message": "",
        "summary": echo_i18n.t("echo.lib.gemini.empty_response", lang),
    }


class _NonRetryableAPIError(RuntimeError):
    """Erreur API HTTP/SSE non réessayable après épuisement des bascules."""


def extract_api_error(data: Any) -> Optional[tuple[int, str, str]]:
    """Extrait (code_http, message, raw_json) si une trame JSON/SSE contient un objet error."""
    if not isinstance(data, dict):
        return None
    target = data.get("response") if isinstance(data.get("response"), dict) else data
    err_obj = target.get("error") or data.get("error")
    if not isinstance(err_obj, dict):
        return None

    raw_code = err_obj.get("code")
    code = 0
    if raw_code is not None and not isinstance(raw_code, bool):
        try:
            code = int(raw_code)
        except (TypeError, ValueError):
            code = 0
    if not code:
        code = ECHO_GOOGLE_RPC_STATUS_TO_HTTP.get(str(err_obj.get("status") or "").upper(), 0)

    msg = str(err_obj.get("message") or err_obj.get("status") or "")
    raw_json = json.dumps(err_obj).decode("utf-8")
    return (code, msg, raw_json)


def _has_irreversible_gemini_output(data: Any) -> bool:
    """Retourne True dès qu'une trame contient une sortie irréversible (texte non-pensée ou outil non cognitif)."""
    if not isinstance(data, dict):
        return False
    target = data.get("response") if isinstance(data.get("response"), dict) else data
    candidates = target.get("candidates") or data.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        return False
    content = candidates[0].get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return False

    for part in parts:
        if not isinstance(part, dict):
            continue
        if "text" in part and not part.get("thought"):
            raw_t = str(part.get("text") or "").replace("<think>", "").replace("</think>", "")
            if "<EPHEMERAL_MESSAGE>" in raw_t or "CRITICAL INSTRUCTION" in raw_t:
                continue
            if raw_t.strip() not in ("", "N", "No", "Non", "None"):
                return True
    return False


async def _iter_sse_json_events(response: httpx.Response) -> AsyncGenerator[dict, None]:
    """Parseur SSE incrémental unique décodant les trames JSON complètes ou fragmentées."""
    buffer = ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
    buffered_lines: list[str] = []

    async for chunk in response.aiter_bytes():
        buffer += decoder.decode(chunk, final=False)
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.strip()
            if line.startswith("data:"):
                payload_part = line[5:].strip()
                if payload_part == "[DONE]":
                    buffered_lines = []
                    return
                buffered_lines.append(payload_part)
            elif line == "" and buffered_lines:
                full_json_str = "\n".join(buffered_lines)
                buffered_lines = []
                try:
                    data = json.loads(full_json_str)
                    if isinstance(data, dict):
                        yield data
                except json.JSONDecodeError:
                    buffered_lines = [full_json_str]

    buffer += decoder.decode(b"", final=True)
    last_line = buffer.strip()
    if last_line.startswith("data:"):
        payload_part = last_line[5:].strip()
        if payload_part == "[DONE]":
            return
        buffered_lines.append(payload_part)
    if buffered_lines:
        full_json_str = "\n".join(buffered_lines)
        try:
            data = json.loads(full_json_str)
            if isinstance(data, dict):
                yield data
        except json.JSONDecodeError:
            pass


def _read_user_service_tier(state_mgr: Any) -> str:
    """Lit le palier API configuré depuis state_mgr en tolérant les stubs sans get_setting."""
    get_setting_fn = getattr(state_mgr, "get_setting", None)
    return (get_setting_fn(API_SERVICE_TIER_SETTING_KEY) if callable(get_setting_fn) else None) or API_SERVICE_TIER_DEFAULT


class _RetryController:
    """Machine à états de résilience partagée entre EchoGeminiClient.call et EchoGeminiClient.stream."""

    def __init__(
        self,
        *,
        auth_providers: List[Dict],
        state_mgr: EchoStateManager,
        raw_tier: Optional[str],
        max_retries: int,
        threshold: int,
        eff_lang: str,
        mode_label: str,
    ) -> None:
        self.auth_providers = auth_providers
        self.state_mgr = state_mgr
        self.tier_cascade = get_api_service_tier_cascade(raw_tier)
        self.tier_idx = 0
        self.max_retries = max_retries
        self.threshold = threshold
        self.eff_lang = eff_lang
        self.mode_label = mode_label
        self.active_idx = 0
        self.attempt = 0
        self.current_delay = ECHO_RETRY_BASE_DELAY
        self.current_url_idx, self.base_url = state_mgr.get_agy_endpoint()
        self.tried_urls = {self.current_url_idx}

    @property
    def provider(self) -> Dict:
        return self.auth_providers[self.active_idx]

    @property
    def current_tier(self) -> str:
        return self.tier_cascade[self.tier_idx]

    @property
    def current_limit(self) -> int:
        return self.max_retries if self.provider.get("type") == AUTH_METHOD_OAUTH2 else self.threshold

    def switch_provider(self) -> bool:
        if self.active_idx < len(self.auth_providers) - 1:
            self.active_idx += 1
            self.tried_urls = {self.current_url_idx}
            self.attempt = 0
            self.current_delay = ECHO_RETRY_BASE_DELAY
            self.tier_idx = 0
            return True
        return False

    def try_escalate_tier(self, headers: Any = None, *, reason: str = "Surcharge 503") -> bool:
        if self.tier_idx + 1 < len(self.tier_cascade):
            prev_tier = self.current_tier
            self.tier_idx += 1
            diag = EchoGeminiClient._format_google_diag_headers(headers)
            print(
                f"[ECHO-TIER] ({self.mode_label}) {reason} sur {prev_tier} -> bascule vers {self.current_tier}{diag}",
                flush=True,
            )
            return True
        return False

    def try_failover_agy_endpoint(self, reason_log: str) -> bool:
        if self.provider.get("type") == AUTH_METHOD_OAUTH2:
            reset_time = (
                datetime.now(timezone.utc) + timedelta(minutes=ECHO_ENDPOINT_LOCK_TIMEOUT_MIN)
            ).isoformat()
            self.state_mgr.lock_agy_endpoint(self.current_url_idx, reset_time)
            new_idx, new_url = self.state_mgr.get_agy_endpoint()
            if new_idx != self.current_url_idx and new_idx not in self.tried_urls:
                self.current_url_idx = new_idx
                self.base_url = new_url
                self.tried_urls.add(new_idx)
                print(reason_log, flush=True)
                return True
        return False

    async def handle_http_error(
        self,
        status_code: int,
        headers: Any,
        read_body: Callable[[], Awaitable[str]],
        target_model: str,
        events: Optional[EchoEvents],
    ) -> bool:
        diag = EchoGeminiClient._format_google_diag_headers(headers)

        # --- FAIL-FAST SUR ERREUR SYNTAXE ---
        if status_code in ECHO_API_FATAL_STATUS_CODES:
            body_text = await read_body()
            stream_suffix = " Stream" if self.mode_label == "Stream" else ""
            print(
                f"[ECHO-HTTP] Erreur {status_code}{stream_suffix} (Bad Request){diag} (model={target_model}): {body_text[:1500]}",
                flush=True,
            )
            raise FatalAPIError(f"Erreur {status_code} (Bad Request) - Payload rejeté par l'API{diag}: {body_text}")

        # --- BASCULEMENT IMMÉDIAT (DROITS/DISPO) ---
        if status_code in ECHO_API_PROVIDER_SWITCH_CODES:
            prev_provider_type = self.provider.get("type")
            if self.switch_provider():
                print(
                    f"[ECHO-RETRY] ({self.mode_label}) Modèle indisponible/401 sur {prev_provider_type}{diag}. Bascule provider...",
                    flush=True,
                )
                return True

        if status_code in ECHO_API_RETRYABLE_STATUS_CODES:
            # 1. --- ESCALADE DE PALIER serviceTier SUR SURCHARGE ---
            if status_code in ECHO_API_TIER_ESCALATION_CODES and self.try_escalate_tier(
                headers, reason=f"Surcharge {status_code}"
            ):
                return True

            # 2. --- FAST-FAILOVER INTRA-RETRY (OAuth2 uniquement) ---
            if self.try_failover_agy_endpoint(
                f"[ECHO-RETRY] ({self.mode_label}) Surcharge ({status_code}). Verrouillage endpoint et bascule immédiate...{diag}"
            ):
                return True

            # 3. --- BACKOFF CLASSIQUE ---
            limit = self.current_limit
            if self.attempt < limit:
                wait_msg = (
                    f"⏳ Limite de débit API ({status_code})."
                    if status_code in (420, 429)
                    else f"⚠️ Surcharge API ({status_code})."
                )
                wait_time = self.current_delay * random.uniform(ECHO_RETRY_JITTER_MIN, ECHO_RETRY_JITTER_MAX)
                err_text = await read_body()
                server_delay = EchoGeminiClient._extract_server_retry_delay(headers, err_text)
                if server_delay:
                    wait_time = max(wait_time, server_delay)
                print(
                    f"[ECHO-RETRY] ({self.mode_label}) {wait_msg} Essai {self.attempt + 1}/{limit} dans {wait_time:.1f}s{diag}...",
                    flush=True,
                )
                await asyncio.sleep(wait_time)
                self.current_delay *= ECHO_RETRY_MULTIPLIER
                self.attempt += 1
                return True

            # 4. --- CHANGEMENT DE PROVIDER (Si Backoff épuisé) ---
            prev_provider_type = self.provider.get("type")
            if self.switch_provider():
                if events:
                    await events.status(
                        echo_i18n.t(
                            "echo.lib.gemini.source_overload_switch",
                            self.eff_lang,
                            provider_type=prev_provider_type,
                        ),
                        done=False,
                    )
                return True

        return False

    async def handle_exception(
        self,
        exc: Exception,
        target_model: str,
        events: Optional[EchoEvents],
    ) -> bool:
        if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
            if self.try_escalate_tier(None, reason=f"Timeout {exc.__class__.__name__}"):
                return True
            if self.try_failover_agy_endpoint(
                f"[ECHO-RETRY] ({self.mode_label}) Timeout ({exc.__class__.__name__}) sur {target_model}. Verrouillage endpoint et bascule immédiate..."
            ):
                return True

        limit = self.current_limit
        if self.attempt < limit:
            wait_time = self.current_delay * random.uniform(ECHO_RETRY_JITTER_MIN, ECHO_RETRY_JITTER_MAX)
            if self.mode_label == "Non-Stream":
                print(
                    f"[EchoGemini] ⚠️ Tentative {self.attempt + 1}/{limit} échouée pour {target_model} : {exc.__class__.__name__} - {str(exc)}"
                )
            if events:
                await events.status(
                    echo_i18n.t(
                        "echo.lib.gemini.reconnecting_attempt",
                        self.eff_lang,
                        attempt=self.attempt + 1,
                        limit=limit,
                        wait_time=f"{wait_time:.1f}",
                    ),
                    done=False,
                )
            await asyncio.sleep(wait_time)
            self.current_delay *= ECHO_RETRY_MULTIPLIER
            self.attempt += 1
            return True

        # --- CHANGEMENT DE PROVIDER AUSSI EN CAS D'ERREUR RÉSEAU FATALE ---
        prev_provider_type = self.provider.get("type")
        if self.switch_provider():
            if events:
                await events.status(
                    echo_i18n.t(
                        "echo.lib.gemini.fatal_source_switch",
                        self.eff_lang,
                        provider_type=prev_provider_type,
                    ),
                    done=False,
                )
            return True

        return False


class EchoGeminiClient:
    """Moteur factorisé pour les appels API Gemini avec Architecture Symétrique (AI Studio & Code Assist)."""

    _MEM_STREAM_BUFFERS: Dict[str, bytes] = {}

    @staticmethod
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

    @staticmethod
    async def ensure_session_rag_collection(
        client: httpx.AsyncClient,
        qdrant_base: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Garantit l'existence de la collection Session RAG et de ses index payload keyword."""
        return await EchoGeminiClient._ensure_qdrant_collection(
            client,
            COLLECTION_SESSION_RAG,
            tuple((f, "keyword") for f in _SESSION_RAG_INDEX_FIELDS),
            _SESSION_RAG_ENSURED_BASES,
            qdrant_base=qdrant_base,
        )

    @staticmethod
    async def ensure_meta_artifacts_collection(
        client: httpx.AsyncClient,
        qdrant_base: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Garantit l'existence de la collection Meta-Artifacts et de ses index payload."""
        return await EchoGeminiClient._ensure_qdrant_collection(
            client,
            COLLECTION_META_ARTIFACTS,
            _META_ARTIFACTS_INDEX_SPECS,
            _META_ARTIFACTS_ENSURED_BASES,
            qdrant_base=qdrant_base,
        )

    @staticmethod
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
            async with httpx.AsyncClient(timeout=30.0) as client:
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

                ok, _ = await EchoGeminiClient.ensure_session_rag_collection(client, base)
                if not ok:
                    return 0

                total_cloned = 0
                for i in range(0, len(cloned_points), 64):
                    batch = cloned_points[i:i + 64]
                    up_resp = await client.put(
                        f"{base}/collections/{COLLECTION_SESSION_RAG}/points?wait=true",
                        json={"points": batch},
                    )
                    if up_resp.status_code not in (200, 206):
                        if up_resp.status_code == 404:
                            _SESSION_RAG_ENSURED_BASES.discard(base)
                        return total_cloned
                    total_cloned += len(batch)
                return total_cloned
        except Exception:
            return 0

    @staticmethod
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

    @staticmethod
    def _extract_server_retry_delay(headers: Any = None, error_text: str = "") -> Optional[float]:
        """Extrait le délai d'attente demandé par le serveur (Retry-After ou google.rpc.RetryInfo), borné à ECHO_RETRY_SERVER_MAX_WAIT_SEC."""
        delay_sec: Optional[float] = None
        if headers:
            ra = headers.get("retry-after") or headers.get("Retry-After")
            if ra:
                try:
                    delay_sec = float(str(ra).strip())
                except ValueError:
                    pass
        if delay_sec is None and error_text:
            m = re.search(r'"retryDelay"\s*:\s*"([0-9.]+)(ms|s)"', error_text)
            if m:
                val = float(m.group(1))
                delay_sec = (val / 1000.0) if m.group(2) == "ms" else val
        if delay_sec is not None and delay_sec > 0:
            return min(delay_sec, float(ECHO_RETRY_SERVER_MAX_WAIT_SEC))
        return None

    @staticmethod
    def _format_google_diag_headers(headers: Any = None) -> str:
        """Extrait les entêtes de corrélation/diagnostic Google (trace-id, sherlog-link) pour les logs d'erreur."""
        return format_google_diag_headers(headers)

    @classmethod
    def register_memory_stream(cls, raw_bytes: bytes) -> str:
        """Enregistre un segment binaire en mémoire vive et retourne son marqueur léger (zéro copie lors de copy.deepcopy)."""
        mem_id = uuid.uuid4().hex
        cls._MEM_STREAM_BUFFERS[mem_id] = raw_bytes
        return f"___ECHO_STREAM_MEM___{mem_id}___"

    @classmethod
    def release_memory_stream(cls, marker_or_id: str) -> None:
        """Libère immédiatement le buffer mémoire associé au marqueur."""
        if not marker_or_id:
            return
        clean_id = marker_or_id.replace("___ECHO_STREAM_MEM___", "").replace("___", "")
        cls._MEM_STREAM_BUFFERS.pop(clean_id, None)

    @staticmethod
    async def _zero_ram_memory_generator(raw_bytes: bytes, json_prefix: bytes, json_suffix: bytes):
        yield json_prefix
        chunk_size = 3 * 1024 * 1024  # Multiple strict de 3 requis pour B64 sans padding interne
        mv = memoryview(raw_bytes)
        total_len = len(raw_bytes)
        for offset in range(0, total_len, chunk_size):
            chunk = bytes(mv[offset:offset + chunk_size])
            b64_chunk = await asyncio.to_thread(base64.b64encode, chunk)
            yield b64_chunk
        yield json_suffix

    @staticmethod
    async def _zero_ram_stream_generator(filepath: str, json_prefix: bytes, json_suffix: bytes):
        yield json_prefix
        chunk_size = 3 * 1024 * 1024  # Multiple strict de 3 requis pour B64 sans padding interne
        
        has_aiofiles = False
        try:
            import aiofiles
            has_aiofiles = True
        except ImportError:
            pass

        if has_aiofiles:
            async with aiofiles.open(filepath, "rb") as f:
                while True:
                    chunk = await f.read(chunk_size)
                    if not chunk: break
                    b64_chunk = await asyncio.to_thread(base64.b64encode, chunk)
                    yield b64_chunk
        else:
            with open(filepath, "rb") as f:
                while True:
                    # Empêcher le blocage de l'Event Loop principal (crucial pour SQLite)
                    chunk = await asyncio.to_thread(f.read, chunk_size)
                    if not chunk: break
                    # L'encodage B64 est CPU-bound, on peut aussi l'offload si nécessaire
                    b64_chunk = await asyncio.to_thread(base64.b64encode, chunk)
                    yield b64_chunk
        yield json_suffix

    @staticmethod
    def _prepare_zero_ram_content(payload: dict):
        """Détecte le Hook Porteur (Fichier ou Mémoire) dans le JSON et prépare le Stream HTTPX. Retourne (generator, content_length)."""
        payload_str = _stdlib_json.dumps(payload)
        match = re.search(r'("data":\s*)"___ECHO_STREAM_(FILE|MEM)___(.*?)___"', payload_str)
        if match:
            mode = match.group(2)
            target = _stdlib_json.loads('"' + match.group(3) + '"')
            parts = payload_str.split(match.group(0), 1)
            if len(parts) != 2:
                raise ValueError("Erreur inattendue de découpage du Hook Zéro-RAM.")
            prefix = (parts[0] + match.group(1) + '"').encode('utf-8')
            suffix = ('"' + parts[1]).encode('utf-8')
            
            if mode == "MEM":
                raw_bytes = EchoGeminiClient._MEM_STREAM_BUFFERS.get(target)
                if raw_bytes is None:
                    raise ValueError(f"Buffer mémoire introuvable ou expiré : {target}")
                raw_size = len(raw_bytes)
                b64_size = ((raw_size + 2) // 3) * 4
                content_length = len(prefix) + b64_size + len(suffix)
                return EchoGeminiClient._zero_ram_memory_generator(raw_bytes, prefix, suffix), str(content_length)
            else:
                # Calcul mathématique exact du Content-Length sur fichier
                file_size = os.path.getsize(target)
                b64_size = ((file_size + 2) // 3) * 4
                content_length = len(prefix) + b64_size + len(suffix)
                return EchoGeminiClient._zero_ram_stream_generator(target, prefix, suffix), str(content_length)
        return None, None

    @staticmethod
    async def _get_auth_headers(provider: Dict, is_agy: bool = False, is_generation: bool = False) -> Dict[str, str]:
        """Génère les en-têtes d'authentification selon le type de fournisseur (Agnostique)."""
        headers = {
            "Content-Type": "application/json",
        }
        p_type = provider.get("type")

        if p_type == AUTH_METHOD_OAUTH2:
            headers["User-Agent"] = ECHO_AGY_USER_AGENT if is_agy else ECHO_USER_AGENT
            token = provider.get("token") # Priorité au token direct fourni
            if not token:
                uid = provider.get("user_id")
                auth = EchoAuth(user_id=uid)
                token = auth.get_auth_data("google_oauth2_access_token", uid)
                last_refresh = float(auth.get_auth_data("google_oauth2_last_refresh", uid) or 0)

                # Rafraîchissement proactif si le jeton est expiré et qu'un refresh_token est présent
                refresh_token = provider.get("refresh_token")
                if refresh_token and (not token or (time.time() - last_refresh) > GOOGLE_OAUTH_TOKEN_LIFETIME):
                    token = await auth.refresh_google_oauth_token(refresh_token, uid)

            if token:
                headers["Authorization"] = f"Bearer {token}"
                if provider.get("auth_mode") in ("business_agent_platform_paygo", "business_licensed_enterprise") and provider.get("project_id"):
                    headers["x-goog-user-project"] = str(provider["project_id"])
            else:
                raise Exception("Échec de récupération du jeton d'accès (OAuth2).")
        else:
            headers["User-Agent"] = ECHO_AISTUDIO_API_CLIENT
            headers["x-goog-api-client"] = ECHO_AISTUDIO_API_CLIENT
            headers["x-goog-api-key"] = provider.get("key")

        return headers

    @staticmethod
    def _normalize_contents_for_api(raw_contents: list) -> list:
        """Normalise en camelCase (inlineData / mimeType) sans dupliquer les buffers Base64 en RAM."""
        if not raw_contents:
            return []
        normalized = []
        for msg in raw_contents:
            if not isinstance(msg, dict):
                normalized.append(msg)
                continue
            new_parts = []
            for part in msg.get("parts", []):
                if not isinstance(part, dict):
                    new_parts.append(part)
                    continue
                if "inline_data" in part:
                    new_part = {k: v for k, v in part.items() if k != "inline_data"}
                    d = part["inline_data"]
                    new_part["inlineData"] = {
                        "mimeType": d.get("mime_type") or d.get("mimeType", "application/octet-stream"),
                        "data": d.get("data", ""),
                    }
                    new_parts.append(new_part)
                elif "inlineData" in part and isinstance(part["inlineData"], dict) and "mime_type" in part["inlineData"]:
                    new_part = dict(part)
                    d = part["inlineData"]
                    new_part["inlineData"] = {
                        "mimeType": d.get("mime_type") or d.get("mimeType", "application/octet-stream"),
                        "data": d.get("data", ""),
                    }
                    new_parts.append(new_part)
                else:
                    new_parts.append(part)
            normalized.append({**msg, "parts": new_parts})
        return normalized

    @staticmethod
    async def _prepare_request_context(
        provider: Dict,
        target_model: str,
        payload: Dict,
        method: str = "generateContent",
        chat_id: str = None,
        enable_paid_credits: bool = False,
        base_url: str = None,
        gen_config_override: Optional[Dict] = None,
        service_tier_override: Optional[str] = None,
    ) -> Optional[Dict]:
        """
        Sélecteur de Protocole Symétrique : Prépare URL, Headers et Payload selon le backend.
        Retourne un dictionnaire de configuration ou None si le fournisseur est invalide.
        """
        # --- CAS 0 : BOUCLIER UNIVERSEL DES OUTILS (ALLOWLIST VIA CONSTANTES) ---
        
        def clean_gemini_schema(schema: dict):
            if not isinstance(schema, dict): return
            keys_to_remove = [k for k in schema.keys() if k not in GEMINI_ALLOWED_SCHEMA_KEYS]
            for k in keys_to_remove: schema.pop(k, None)
            if "properties" in schema and isinstance(schema["properties"], dict):
                for v in schema["properties"].values(): clean_gemini_schema(v)
            if "items" in schema and isinstance(schema["items"], dict):
                clean_gemini_schema(schema["items"])

        if "tools" in payload and isinstance(payload["tools"], list):
            for t in payload["tools"]:
                for fn in (t.get("functionDeclarations") or t.get("function_declarations") or []):
                    if "parameters" in fn:
                        clean_gemini_schema(fn["parameters"])

        p_type = provider.get("type")
        is_agy = (p_type == AUTH_METHOD_OAUTH2)
        is_generation = method in ["generateContent", "streamGenerateContent"]
        headers = await EchoGeminiClient._get_auth_headers(provider, is_agy=is_agy, is_generation=is_generation)

        # --- CAS 1 & 2 : RÉSOLUTION DU MODÈLE TECHNIQUE VIA LE SSOT ---
        model_config = ECHO_MODELS_REGISTRY.get(target_model)
        if model_config:
            target_model = model_config["ca_model_id"] if is_agy else model_config["ai_studio_id"]

        effective_gen_conf = copy.deepcopy(
            payload.get("generationConfig")
            or (model_config or {}).get("generationConfig", {})
        )
        if gen_config_override:
            # Fusion profonde de imageConfig (évite l'écrasement aspectRatio/imageSize/background)
            override = copy.deepcopy(gen_config_override)
            img_override = override.pop("imageConfig", None)
            effective_gen_conf.update(override)
            if isinstance(img_override, dict):
                base_img = effective_gen_conf.get("imageConfig")
                effective_gen_conf["imageConfig"] = {
                    **(base_img if isinstance(base_img, dict) else {}),
                    **img_override,
                }

        if service_tier_override is not None:
            raw_tier = service_tier_override
        else:
            uid = provider.get("user_id")
            raw_tier = (EchoStateManager(user_id=uid).get_setting(API_SERVICE_TIER_SETTING_KEY) if uid else None) or API_SERVICE_TIER_DEFAULT
        service_tier = resolve_api_service_tier(raw_tier, is_agy=is_agy)

        # --- CAS 1 : PROTOCOLE API ANTIGRAVITY (OAuth2) ---
        if is_agy:
            if not model_config:
                target_model = get_ca_model_id(target_model)

            project_id = provider.get("project_id")

            if not project_id:
                return None

            api_url = f"{base_url}:{method}"
            if method == "streamGenerateContent":
                api_url += "?alt=sse"

            prompt_id = "agy-echo"
            try:
                # Extraction intelligente du texte pour l'ID de prompt
                if "contents" in payload:
                    first_msg = payload.get("contents", [{}])[0].get("parts", [{}])[0].get("text", "")
                else:
                    first_msg = ""

                if first_msg:
                    prompt_id = f"agy-{hashlib.sha256(first_msg.encode()).hexdigest()[:16]}"
            except: pass

            # ENCAPSULATION DU PAYLOAD (Code Assist Strict)
            # Harmonisation tool_config (owui) -> toolConfig (API)
            t_conf = payload.get("toolConfig") or payload.get("tool_config")

            # Adaptation generationConfig → protocole Code Assist (echo_protocol.py).
            # Depuis echo_protocol v1.1 : thinkingConfig passe à travers (CA l'accepte).
            # Cap maxOutputTokens à MAX_TOKENS_DEFAULT (65535 — corrige le 400 prod Gemini 3.1).
            gen_conf = build_ca_generation_config(effective_gen_conf)

            request_body = {
                "contents": EchoGeminiClient._normalize_contents_for_api(payload.get("contents", [])),
                "systemInstruction": payload.get("systemInstruction"),
                "generationConfig": gen_conf,
                "tools": payload.get("tools"),
                "toolConfig": t_conf,
                "safetySettings": payload.get("safetySettings", ECHO_SAFETY_SETTINGS),
                "sessionId": chat_id,
                "serviceTier": service_tier,
            }

            # Suppression des valeurs None (L'API Code Assist rejette les nulls explicites)
            request_body = {k: v for k, v in request_body.items() if v is not None}

            wrapped_payload = {
                "model": target_model,
                "project": ECHO_GLOBAL_TENANT_PROJECT_ID,
                "user_prompt_id": prompt_id, # Correction : snake_case requis ici
                "request_id": f"req-{uuid.uuid4().hex}",
                "request": request_body,
                "userAgent": "antigravity",
                "requestType": (model_config or {}).get("request_type", "agent")
            }

            # CRÉDITS AI — opt-in via UserValve pipe ou préférence persistée identity.db
            is_credits_allowed = enable_paid_credits
            if not is_credits_allowed and provider.get("user_id"):
                try:
                    _state = EchoStateManager(user_id=provider["user_id"])
                    raw_val = _state.get_setting("enable_paid_credits")
                    is_credits_allowed = str(raw_val).strip().lower() in ("true", "1", "yes")
                except Exception:
                    pass

            if is_credits_allowed:
                # Le forfait régulier est toujours débité en premier par Google.
                # enabledCreditTypes n'est consommé qu'en cas d'épuisement du quota.
                wrapped_payload["enabledCreditTypes"] = ["GOOGLE_ONE_AI"]

            return {"url": api_url, "headers": headers, "payload": wrapped_payload}

        # --- CAS 2 : PROTOCOLE AI STUDIO (API Key) ---
        else:
            api_url = f"{GOOGLE_API_BASE_URL}/models/{target_model}:{method}"
            if method == "streamGenerateContent":
                api_url += "?alt=sse"

            # Harmonisation stricte pour l'API publique AI Studio
            t_conf = payload.get("toolConfig") or payload.get("tool_config")
            
            contents = EchoGeminiClient._normalize_contents_for_api(payload.get("contents", []))
            
            request_body = {
                "contents": contents,
                "systemInstruction": payload.get("systemInstruction"),
                "generationConfig": normalize_generation_config(effective_gen_conf),
                "tools": payload.get("tools"),
                "toolConfig": t_conf,
                "safetySettings": payload.get("safetySettings", ECHO_SAFETY_SETTINGS),
                "serviceTier": service_tier,
            }

            request_body = {k: v for k, v in request_body.items() if v is not None}

            return {"url": api_url, "headers": headers, "payload": request_body}

    @staticmethod
    async def generate_embedding(
        text: str, 
        task_type: Literal["query", "document"], 
        __user__: dict, 
        __metadata__: dict, 
        title: str = None,
        max_retries: int = 1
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
            "input": text
        }
        
        headers = {}
        if __user__ and "id" in __user__:
            headers["X-OpenWebUI-User-Id"] = str(__user__["id"])
        
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                client = await _get_global_client()
                resp = await client.post(f"{ECHO_EMBEDDING_URL}/embeddings", headers=headers, json=payload, timeout=300.0)
                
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

    @staticmethod
    async def call_distillation(
        prompt: str, 
        __user__: dict, 
        __metadata__: dict, 
        is_json: bool = True,
        parts: Optional[List[Dict]] = None,
        max_tokens: int = 65535,  # 65535. Surchargeable : ex. 8192 (RAG), 2048 (brief).
        target_model: Optional[str] = None,
        system_instruction: Optional[str] = None,
        timeout: int = 120,
        response_schema: Optional[Union[Type[BaseModel], dict]] = None,
        override_thinking: Optional[str] = None,
    ) -> Union[Dict, str]:
        """
        Exécute une tâche de distillation (extraction sémantique).
        Route exclusivement vers l'API Gemini (MODEL_DISTILLATION) suite à la rationalisation (suppression Gemma).
        """
        
        user_id = (__user__ or {}).get("id", "system")
        chat_id = (__metadata__ or {}).get("chat_id")
        
        # Résolution du modèle
        actual_model = target_model if target_model else MODEL_DISTILLATION

        # 1. Préparation du contenu
        contents = parts if parts else [{"role": "user", "parts": [{"text": prompt}]}]

        # --- ROUTAGE API ---
        base_gen = copy.deepcopy(ECHO_MODELS_REGISTRY.get(actual_model, ECHO_MODELS_REGISTRY.get("MODEL_ZEPHYR", {})).get("generationConfig", {}))
        base_gen["maxOutputTokens"] = max_tokens
        if override_thinking:
            if "thinkingConfig" not in base_gen:
                base_gen["thinkingConfig"] = {}
            base_gen["thinkingConfig"]["thinkingLevel"] = override_thinking
        
        payload = {
            "contents": contents,
            "generationConfig": base_gen
        }
        
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
            
        if response_schema is not None:
            is_json = True
            payload["generationConfig"]["responseSchema"] = normalize_response_schema(response_schema)
        if is_json:
            payload["generationConfig"]["responseMimeType"] = "application/json"

        try:
            data = await EchoGeminiClient.call(
                actual_model, payload, user_id, timeout=timeout, chat_id=chat_id
            )

            # Extraction et Nettoyage (exclusion stricte des parts de pensée native Gemini)
            target = data.get("response", {}) if "response" in data else data
            candidates = target.get("candidates", [])
            if not candidates:
                return {} if is_json else ""

            parts_list = candidates[0].get("content", {}).get("parts", [])
            full_text = "".join([p.get("text", "") for p in parts_list if not p.get("thought")])
            clean_text, _ = split_thought_process(full_text)

            if is_json:
                if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
                    return response_schema.model_validate_json(clean_text).model_dump()
                return std_json.loads(clean_text)
            return clean_text
        except Exception as e:
            print(f"[EchoGeminiClient.call_distillation] Error ({actual_model}): {e}", flush=True)
            return {} if is_json else ""

    @staticmethod
    async def index_text_in_ephemeral_rag(
        distillate: str,
        source_id: str,
        uid: str,
        chat_id: str,
        __user__: dict,
        __metadata__: dict,
        max_chunk: Optional[int] = None,
        timeout: int = 180,
        unique_seed: Optional[str] = None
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
            async with httpx.AsyncClient(timeout=timeout) as client:
                ok, err = await EchoGeminiClient.ensure_session_rag_collection(client, qdrant_base)
                if not ok:
                    return 0, err

                # --- 4. GÉNÉRATION DES EMBEDDINGS ET CONSTRUCTION DES POINTS ---
                sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
                active_sub_sid = sub_ctx.get("sub_sid") if (sub_ctx and sub_ctx.get("is_subagent")) else None
                for i, chunk in enumerate(chunks):
                    vector = await EchoGeminiClient.generate_embedding(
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
                            "timestamp": int(time.time())
                        }
                        if active_sub_sid:
                            payload_data["sub_sid"] = active_sub_sid
                        if unique_seed and source_id == SESSION_RAG_CONVERSATION_SOURCE_ID:
                            payload_data["message_id"] = str(unique_seed)

                        points.append({
                            "id": point_id,
                            "vector": vector,
                            "payload": payload_data
                        })

                if not points:
                    return 0, "Aucun embedding généré (worker d'embedding indisponible ?)"

                # --- 5. UPSERT ADDITIF (non destructif) ---
                upsert_resp = await client.put(
                    f"{qdrant_base}/collections/{COLLECTION_SESSION_RAG}/points",
                    json={"points": points}
                )
                if upsert_resp.status_code not in (200, 206):
                    if upsert_resp.status_code == 404:
                        _SESSION_RAG_ENSURED_BASES.discard(qdrant_base.rstrip("/"))
                    return 0, f"Erreur Qdrant upsert : HTTP {upsert_resp.status_code} — {upsert_resp.text[:100]}"

        except Exception as e:
            return 0, str(e)

        return len(points), ""

    @staticmethod
    async def call(
        target_model: str,
        payload: dict,
        user_id: str,
        auth_providers: Optional[List[Dict]] = None,
        threshold: int = ECHO_API_KEY_RETRIES,
        max_retries: int = ECHO_API_MAX_RETRIES,
        events: Optional[EchoEvents] = None,
        timeout: int = ECHO_LLM_CALL_TIMEOUT,
        chat_id: str = None,
        enable_paid_credits: bool = False,
        gen_config_override: Optional[Dict] = None,
        lang: Optional[str] = None,
    ) -> dict:
        eff_lang = lang or echo_i18n.resolve_backend_lang(user_id=user_id)
        # Résolution des identités d'accès aux modèles pour cet utilisateur
        if not auth_providers:
            auth = EchoAuth(user_id=user_id)
            auth_providers = await auth.get_ordered_auth_providers(user_id=user_id)

        if not auth_providers: raise ValueError(f"Aucune identité d'accès aux modèles configurée pour l'utilisateur {user_id}.")

        state_mgr = EchoStateManager(user_id=user_id)
        raw_tier = _read_user_service_tier(state_mgr)
        retry = _RetryController(
            auth_providers=auth_providers,
            state_mgr=state_mgr,
            raw_tier=raw_tier,
            max_retries=max_retries,
            threshold=threshold,
            eff_lang=eff_lang,
            mode_label="Non-Stream",
        )

        while retry.attempt <= max_retries:
            client = await _get_global_client()
            provider = retry.provider

            # Préparation symétrique de la requête
            # MESSAGE_SHADOWS: Injection de contexte persistant (RAG-lite)
            try:
                req_ctx = await EchoGeminiClient._prepare_request_context(
                    provider,
                    target_model,
                    payload,
                    "generateContent",
                    chat_id=chat_id,
                    enable_paid_credits=enable_paid_credits,
                    base_url=retry.base_url,
                    gen_config_override=gen_config_override,
                    service_tier_override=retry.current_tier,
                )
                if not req_ctx:
                    # Fail-over immédiat si configuration incomplète (ex: Project ID manquant)
                    if events:
                        await events.status(
                            echo_i18n.t(
                                "echo.lib.gemini.incomplete_config_switch",
                                eff_lang,
                                provider_type=provider["type"],
                            ),
                            done=False,
                        )
                    if retry.switch_provider():
                        continue
                    raise Exception(f"Configuration d'authentification {provider['type']} invalide (Project ID manquant).")

                stream_content, content_length = EchoGeminiClient._prepare_zero_ram_content(req_ctx["payload"])
                if stream_content:
                    if content_length:
                        req_ctx["headers"]["Content-Length"] = content_length
                    request = client.build_request(
                        "POST", req_ctx["url"], headers=req_ctx["headers"],
                        content=stream_content, timeout=build_httpx_timeout(timeout)
                    )
                    resp = await client.send(request)
                else:
                    resp = await client.post(req_ctx["url"], json=req_ctx["payload"], headers=req_ctx["headers"], timeout=build_httpx_timeout(timeout))

                if resp.status_code == 200:
                    json_data = resp.json()
                    api_err = extract_api_error(json_data)
                    if api_err:
                        err_code, err_msg, err_raw = api_err

                        async def _read_json_err() -> str:
                            return err_raw

                        if await retry.handle_http_error(err_code, resp.headers, _read_json_err, target_model, events):
                            continue
                        raise _NonRetryableAPIError(f"Erreur API ({err_code}): {err_msg}")

                    # Déverrouillage proactif sur succès (Auto-Heal)
                    if provider.get("type") == AUTH_METHOD_OAUTH2:
                        state_mgr.unlock_agy_endpoint(retry.current_url_idx)
                    # NORMALISATION : Déballage automatique de l'enveloppe Code Assist (OAuth2)
                    unwrapped = json_data.get("response", json_data) if isinstance(json_data, dict) else json_data
                    if isinstance(unwrapped, dict) and not unwrapped.get("candidates"):
                        diag_empty = describe_empty_llm_response(json_data, lang=eff_lang)
                        if diag_empty["is_prompt_blocked"]:
                            print(
                                f"[ECHO-INFERENCE] Requête bloquée sur {target_model} "
                                f"(reason={diag_empty['reason']}, raw={diag_empty['raw_message']!r})",
                                flush=True,
                            )
                            raise PromptBlockedError(
                                diag_empty["reason"],
                                diag_empty["summary"],
                                diag_empty["raw_message"],
                            )
                    return unwrapped

                async def _read_resp_body() -> str:
                    return resp.text or ""

                if await retry.handle_http_error(resp.status_code, resp.headers, _read_resp_body, target_model, events):
                    continue

                if resp.status_code >= 400:
                    diag = EchoGeminiClient._format_google_diag_headers(resp.headers)
                    if diag:
                        print(f"[ECHO-HTTP] Erreur {resp.status_code}{diag}", flush=True)
                resp.raise_for_status()
            except (FatalAPIError, httpx.HTTPStatusError, _NonRetryableAPIError):
                raise
            except Exception as e:
                if await retry.handle_exception(e, target_model, events):
                    continue
                raise e
        raise Exception("Échec après épuisement total.")

    @staticmethod
    async def call_cascade(
        target_model_key: str,
        payload: dict,
        user_id: str,
        metadata: dict = None,
        events: Optional[EchoEvents] = None,
        threshold: int = ECHO_API_KEY_RETRIES,
        max_retries: int = ECHO_API_MAX_RETRIES,
        timeout: int = ECHO_LLM_CALL_TIMEOUT,
        chat_id: str = None,
        include_thoughts: bool = False,
        enable_paid_credits: bool = False,
        response_schema: Optional[Union[Type[BaseModel], dict]] = None,
        override_thinking: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> tuple:
        """
        Appel LLM avec cascade descendante centralisée.
        Gère : clamping (politique Pipe), thinkingConfig auto, cascade sur 429/503, toast, crédits.
        Retourne (response_data, model_key_used, reason).
        reason est None si nominal, sinon chaîne expliquant la divergence modèle.
        """
        eff_lang = lang or echo_i18n.resolve_backend_lang(
            user_id=user_id,
            meta_vars=(metadata or {}).get("variables")
            if isinstance(metadata, dict)
            else None,
        )
        # 1. Clamping via politique Pipe (lecture __metadata__ → fallback identity.db)
        clean_target = parse_model_thinking_spec(target_model_key)[0] or target_model_key
        clamped_key = clamp_model(clean_target, metadata, user_id=user_id)

        # Résolution de l'autorisation des crédits : paramètre > metadata > identity.db
        resolved_paid_credits = enable_paid_credits
        if not resolved_paid_credits and metadata and isinstance(metadata, dict):
            resolved_paid_credits = bool(metadata.get("_echo_enable_paid_credits", False))
        if not resolved_paid_credits and user_id:
            try:
                _state = EchoStateManager(user_id=user_id)
                raw_val = _state.get_setting("enable_paid_credits")
                resolved_paid_credits = str(raw_val).strip().lower() in ("true", "1", "yes")
            except Exception:
                pass

        reason = None  # Tracker de raison pour le warning

        # Notification si le modèle a été ajusté par la politique
        if clamped_key != clean_target:
            reason = f"{clean_target} unavailable (policy)"
            if events:
                await events.status(
                    echo_i18n.t(
                        "echo.lib.gemini.pipe_policy_clamped",
                        eff_lang,
                        target=clean_target,
                        clamped=clamped_key,
                    ),
                    done=False,
                )

        # 2. Construction cascade descendante depuis le modèle clampé
        cascade = get_descending_cascade(clamped_key, include_start=True)

        # Préservation des surcharges explicites passées par l'appelant ou en argument
        caller_gen_cfg = copy.deepcopy(payload.get("generationConfig")) if isinstance(payload.get("generationConfig"), dict) else {}
        caller_thinking = (caller_gen_cfg.get("thinkingConfig") or {}).get("thinkingLevel")
        effective_override_thinking = override_thinking
        if not effective_override_thinking and caller_thinking:
            target_nominal_thinking = (
                (ECHO_MODELS_REGISTRY.get(clean_target, {}).get("generationConfig") or {})
                .get("thinkingConfig") or {}
            ).get("thinkingLevel")
            if caller_thinking != target_nominal_thinking:
                effective_override_thinking = caller_thinking
        extra_gen_keys = {
            k: v for k, v in caller_gen_cfg.items()
            if k not in ("temperature", "topP", "topK", "thinkingConfig")
        }
        if response_schema is not None:
            extra_gen_keys["responseSchema"] = normalize_response_schema(response_schema)
            extra_gen_keys["responseMimeType"] = "application/json"

        # 3. Tentatives en cascade
        last_blocked_err: Optional[PromptBlockedError] = None
        for model_key in cascade:
            actual_model = model_key
            gen_cfg = get_generation_config(
                model_key,
                override_thinking=effective_override_thinking,
                is_fallback_cascade=(model_key != clamped_key),
                include_thoughts=include_thoughts,
            )
            if extra_gen_keys:
                gen_cfg.update(copy.deepcopy(extra_gen_keys))
            payload["generationConfig"] = gen_cfg

            try:
                data = await EchoGeminiClient.call(
                    target_model=actual_model,
                    payload=payload,
                    user_id=user_id,
                    threshold=threshold,
                    max_retries=max_retries,
                    events=events,
                    timeout=timeout,
                    chat_id=chat_id,
                    enable_paid_credits=resolved_paid_credits,
                    lang=eff_lang,
                )
                # Confirmation du modèle effectif (visible dans le status)
                if model_key != clamped_key:
                    # Cascade descendante technique (429/503) ou repli après blocage filtre isolé
                    reason = (
                        f"{clamped_key} blocked (inference filter fallback)"
                        if last_blocked_err is not None
                        else f"{clamped_key} unavailable (API error)"
                    )
                    if events:
                        await events.status(
                            echo_i18n.t(
                                "echo.lib.gemini.cascade_fallback_status",
                                eff_lang,
                                clamped=clamped_key,
                                model=model_key,
                            ),
                            done=False,
                        )
                return data, model_key, reason

            except PromptBlockedError as pbe:
                last_blocked_err = pbe
                if events and model_key != cascade[-1]:
                    await events.status(
                        echo_i18n.t(
                            "echo.lib.gemini.model_blocked_fallback",
                            eff_lang,
                            model=model_key,
                            reason=pbe.block_reason,
                        ),
                        done=False,
                    )
                continue

            except FatalAPIError as fe:
                print(
                    f"[ECHO-CASCADE] FatalAPIError sur {model_key}: {str(fe)[:1500]}",
                    flush=True,
                )
                raise

            except Exception as e:
                err_msg = str(e)[:60]
                if isinstance(e, (httpx.TimeoutException, asyncio.TimeoutError)):
                    err_msg = "Allocated time elapsed (Timeout)"
                elif not err_msg:
                    err_msg = e.__class__.__name__

                # Toast warning sur erreur technique (tous modes)
                if events:
                    await events.toast(
                        echo_i18n.t(
                            "echo.lib.gemini.model_unavailable_toast",
                            eff_lang,
                            model=model_key,
                        ),
                        "warning",
                    )
                    await events.status(
                        echo_i18n.t(
                            "echo.lib.gemini.model_error_fallback_status",
                            eff_lang,
                            model=model_key,
                            err_msg=err_msg,
                        ),
                        done=False,
                    )
                continue

        if last_blocked_err is not None:
            raise last_blocked_err

        # Tous les modèles ont échoué — signal final
        if events:
            await events.toast(
                echo_i18n.t(
                    "echo.lib.gemini.cascade_exhausted_toast", eff_lang
                ),
                "error",
            )
            await events.status(
                echo_i18n.t(
                    "echo.lib.gemini.cascade_exhausted_status",
                    eff_lang,
                    clamped=clamped_key,
                ),
                done=True,
            )
        return None, None, f"{clamped_key} unavailable (cascade exhausted)"

    @staticmethod
    async def stream(
        target_model: str,
        payload: dict,
        user_id: str,
        auth_providers: Optional[List[Dict]] = None,
        threshold: int = ECHO_API_KEY_RETRIES,
        max_retries: int = ECHO_API_MAX_RETRIES,
        events: Optional[EchoEvents] = None,
        process_callback: Optional[Any] = None,
        timeout: int = ECHO_LLM_STREAM_TIMEOUT,
        chat_id: str = None,
        enable_paid_credits: bool = False,
        lang: Optional[str] = None,
        on_retry: Optional[Callable[[], None]] = None,
        is_committed: Optional[Callable[[], bool]] = None,
    ) -> AsyncGenerator[Union[str, Dict], None]:
        eff_lang = lang or echo_i18n.resolve_backend_lang(user_id=user_id)
        # Résolution des identités d'accès aux modèles (si non fourni par le pipe)
        if not auth_providers:
            auth = EchoAuth(user_id=user_id)
            auth_providers = await auth.get_ordered_auth_providers(user_id=user_id)

        if not auth_providers:
            raise ValueError(f"🚫 Aucune identité d'accès aux modèles disponible pour l'utilisateur {user_id}.")

        state_mgr = EchoStateManager(user_id=user_id)
        raw_tier = _read_user_service_tier(state_mgr)
        retry = _RetryController(
            auth_providers=auth_providers,
            state_mgr=state_mgr,
            raw_tier=raw_tier,
            max_retries=max_retries,
            threshold=threshold,
            eff_lang=eff_lang,
            mode_label="Stream",
        )

        while retry.attempt <= max_retries:
            client = await _get_global_client()
            provider = retry.provider
            has_committed_output = False

            try:
                req_ctx = await EchoGeminiClient._prepare_request_context(
                    provider,
                    target_model,
                    payload,
                    "streamGenerateContent",
                    chat_id=chat_id,
                    enable_paid_credits=enable_paid_credits,
                    base_url=retry.base_url,
                    service_tier_override=retry.current_tier,
                )
                if not req_ctx:
                    if events:
                        await events.status(
                            echo_i18n.t(
                                "echo.lib.gemini.incomplete_config_switch",
                                eff_lang,
                                provider_type=provider["type"],
                            ),
                            done=False,
                        )
                    if retry.switch_provider():
                        continue
                    yield echo_i18n.t(
                        "echo.lib.gemini.invalid_auth_config_project_id",
                        eff_lang,
                        provider_type=provider["type"],
                    )
                    return

                stream_content, content_length = EchoGeminiClient._prepare_zero_ram_content(req_ctx["payload"])
                if stream_content:
                    req_headers = dict(req_ctx["headers"])
                    if content_length:
                        req_headers["Content-Length"] = content_length
                    stream_ctx = client.stream(
                        "POST",
                        req_ctx["url"],
                        content=stream_content,
                        headers=req_headers,
                        timeout=build_httpx_timeout(timeout),
                    )
                else:
                    stream_ctx = client.stream(
                        "POST",
                        req_ctx["url"],
                        content=json.dumps(req_ctx["payload"]),
                        headers=req_ctx["headers"],
                        timeout=build_httpx_timeout(timeout),
                    )

                should_retry = False
                async with stream_ctx as r:
                    if r.status_code != 200:
                        async def _read_stream_body() -> str:
                            try:
                                return (await r.aread()).decode("utf-8", errors="replace")
                            except Exception:
                                return ""

                        if await retry.handle_http_error(r.status_code, r.headers, _read_stream_body, target_model, events):
                            continue

                        if r.status_code >= 400:
                            diag = EchoGeminiClient._format_google_diag_headers(r.headers)
                            if diag:
                                print(f"[ECHO-HTTP] Erreur {r.status_code}{diag}", flush=True)
                        r.raise_for_status()

                    if process_callback:
                        # Déverrouillage proactif sur succès (Auto-Heal)
                        if provider.get("type") == AUTH_METHOD_OAUTH2:
                            state_mgr.unlock_agy_endpoint(retry.current_url_idx)
                        try:
                            async for chunk in process_callback(r):
                                yield chunk
                        except asyncio.CancelledError:
                            # Annulation uvicorn (shutdown container) — doit se propager.
                            print("[EchoGemini] ⚠️ Tâche SSE annulée (shutdown). Re-propagation.")
                            raise
                        break

                    endpoint_unlocked = False
                    try:
                        async for data in _iter_sse_json_events(r):
                            api_err = extract_api_error(data)
                            if api_err:
                                err_code, err_msg, err_raw = api_err
                                if err_code in ECHO_API_FATAL_STATUS_CODES:
                                    raise FatalAPIError(
                                        f"Erreur {err_code} (Bad Request) - Payload rejeté par l'API: {err_raw}"
                                    )
                                committed = bool(is_committed()) if callable(is_committed) else has_committed_output
                                if not committed:
                                    print(
                                        f"[ECHO-SSE] ({retry.mode_label}) Erreur SSE {err_code} sur {retry.current_tier} (committed=False, model={target_model}) -> routage _RetryController",
                                        flush=True,
                                    )
                                    async def _read_sse_err() -> str:
                                        return err_raw

                                    if await retry.handle_http_error(
                                        err_code, r.headers, _read_sse_err, target_model, events
                                    ):
                                        if callable(on_retry):
                                            on_retry()
                                        should_retry = True
                                        break
                                    raise _NonRetryableAPIError(f"Erreur API SSE ({err_code}): {err_msg}")
                                print(
                                    f"[ECHO-SSE] ({retry.mode_label}) Erreur SSE {err_code} sur {retry.current_tier} (committed=True, model={target_model}) -> remontée directe sans retry",
                                    flush=True,
                                )
                                yield data
                                break
                            else:
                                if not endpoint_unlocked and provider.get("type") == AUTH_METHOD_OAUTH2:
                                    state_mgr.unlock_agy_endpoint(retry.current_url_idx)
                                    endpoint_unlocked = True
                                if not has_committed_output and _has_irreversible_gemini_output(data):
                                    has_committed_output = True
                                yield data
                    except asyncio.CancelledError:
                        print("[EchoGemini] ⚠️ Tâche SSE annulée (shutdown). Re-propagation.")
                        raise

                if should_retry:
                    continue
                break
            except (FatalAPIError, httpx.HTTPStatusError, _NonRetryableAPIError):
                raise
            except Exception as e:
                committed = bool(is_committed()) if callable(is_committed) else has_committed_output
                if not committed and await retry.handle_exception(e, target_model, events):
                    if callable(on_retry):
                        on_retry()
                    continue
                raise e

