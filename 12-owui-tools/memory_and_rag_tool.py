# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Memory & RAG Tool
author: Wilfried BARNAVON
version: 6.49.2.2
description: ECHO Toolbox pour gestion RAG (Sessions & Codex).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.49.2.2: Retour de status.results (memory_id, artifact_name, importance, score) dans search_meta_artifacts (modes semantic et chronological).
# 6.49.2.1: Rend memory_id optionnel en création (auto-préfixage et génération via resolve_meta_memory_id, retour status.memory_id/created), obligatoire en modification/suppression (validate_meta_memory_id_prefixed) et rejet invalid_memory_id pré-embedding.
# 6.46.0.1: Factorisation _StatusScope (clôture garantie done=True) et _resolve_lang, validation runtime META_ARTIFACT_NAMES et normalisation strip.
# 6.45.3.1: Support des 3 registres META_ARTIFACT_LITERAL (dont writing_styles), memory_id déterministe via normalize_meta_memory_id/build_meta_artifact_point_id, ensure_meta_artifacts_collection, conservation des tags si tags=None et tri global par importance/date.
# 6.43.14.1: Bascule des appels Qdrant sur get_internal_http_client() et remontée top-level des constantes echo_constants.
# 6.38.1.1: Passage de meta_vars (__metadata__['variables']) dans resolve_backend_lang.

from typing import Optional, Any, Literal
from datetime import datetime, timezone
import contextlib
import difflib
import sys
import logging
import time
import httpx
from pydantic import BaseModel, Field

# Importations ECHO Strictes (Volume Docker)
sys.path.append("/app/backend/echo_libs")
import echo_i18n
from echo_events import EchoEvents
from echo_core import echo_tool, wrap_tool_output, EchoCompactionEngine  # noqa: E402
from echo_gemini_client import EchoGeminiClient
from echo_session_gc import build_branch_rag_filter
from echo_constants import (
    COLLECTION_META_ARTIFACTS, COLLECTION_SESSION_RAG,
    MEMORY_IMPORTANCE_WEIGHTS, MEMORY_IMPORTANCE_LABELS,
    ECHO_QDRANT_URL, ECHO_SUBAGENT_CONTEXT, META_ARTIFACT_LITERAL,
    META_ARTIFACT_NAMES, build_meta_artifact_point_id,
    resolve_meta_memory_id, validate_meta_memory_id_prefixed,
)
from echo_http import get_internal_http_client
from echo_channels import resolve_active_channel_context

try:
    from open_webui.models.chats import Chats
except ImportError:
    Chats = None

# Configuration du Logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ECHO-MEMORY-TOOL")


class _StatusScope:
    """Garantit la clôture done=True du dernier statut UI actif en sortie anticipée ou erreur."""

    def __init__(self, events: EchoEvents):
        self._events = events
        self._active_text: Optional[str] = None

    async def step(self, text: str) -> None:
        self._active_text = text
        await self._events.status(text, done=False)

    async def done(self, text: str) -> None:
        self._active_text = None
        await self._events.status(text, done=True)

    async def aclose(self) -> None:
        if self._active_text is not None:
            text = self._active_text
            self._active_text = None
            await self._events.status(text, done=True)


class Tools:
    class Valves(BaseModel):
        SCORE_THRESHOLD: float = Field(default=0.45, description="Seuil de confiance minimal pour la recherche sémantique (0.0 à 1.0).")
        RECALL_TIMEOUT: int = Field(default=60, description="Délai d'attente maximum (secondes) pour les requêtes Qdrant.")
        DEBUG_MODE: bool = Field(default=False, description="Affiche les détails techniques dans les logs.")

    def __init__(self):
        self.valves = self.Valves()

    @staticmethod
    def _resolve_lang(user_id: Any, metadata: Optional[dict]) -> str:
        return echo_i18n.resolve_backend_lang(
            user_id=str(user_id or ""),
            meta_vars=metadata.get("variables") if isinstance(metadata, dict) else None,
        )

    def _parse_iso_date(self, date_str: Optional[str], is_end_of_day: bool = False) -> Optional[int]:
        if not date_str:
            return None
        try:
            if "T" not in date_str and len(date_str) <= 10:
                date_str += "T23:59:59" if is_end_of_day else "T00:00:00"
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            return None

    @staticmethod
    def _format_rag_ts(ts: Any) -> str:
        if not ts:
            return "Date inconnue"
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _deduplicate_snippets(items: list, max_items: int) -> list:
        """Déduplique une liste de dicts contenant payload.text (ratio > 0.85) jusqu'à max_items."""
        selected = []
        seen_texts = []
        for item in items:
            if len(selected) >= max_items:
                break
            txt = (item.get("payload") or {}).get("text", "")
            if any(difflib.SequenceMatcher(None, txt, s).ratio() > 0.85 for s in seen_texts):
                continue
            seen_texts.append(txt)
            selected.append(item)
        return selected

    @staticmethod
    async def _scroll_session_headers(
        client: httpx.AsyncClient,
        collection: str,
        must_filters: list,
        payload_keys: list,
        max_pages: Optional[int] = None,
        timeout: Any = 60.0,
    ) -> tuple:
        """Parcourt les métadonnées légères (sans texte ni vecteur) de Qdrant par pages de 256."""
        all_points = []
        next_offset = None
        pages = 0
        truncated = False
        url = f"{ECHO_QDRANT_URL}/collections/{collection}/points/scroll"
        while True:
            if max_pages is not None and pages >= max_pages:
                truncated = True
                break
            body: dict = {
                "filter": {"must": must_filters},
                "limit": 256,
                "with_payload": payload_keys,
                "with_vector": False,
            }
            if next_offset is not None:
                body["offset"] = next_offset
            resp = await client.post(url, json=body, timeout=timeout)
            if resp.status_code == 404:
                return [], False, None
            if resp.status_code != 200:
                return None, False, f"❌ Erreur Qdrant : {resp.text}"
            res_obj = resp.json().get("result") or {}
            pts = res_obj.get("points") or []
            all_points.extend(pts)
            pages += 1
            next_offset = res_obj.get("next_page_offset")
            if next_offset is None or not pts:
                break
        return all_points, truncated, None

    @staticmethod
    async def _fetch_session_points(
        client: httpx.AsyncClient,
        collection: str,
        point_ids: list,
        payload_keys: list,
        timeout: Any = 60.0,
    ) -> tuple:
        """Hydrate uniquement les payloads des IDs ciblés en une requête POST /points."""
        if not point_ids:
            return {}, None
        resp = await client.post(
            f"{ECHO_QDRANT_URL}/collections/{collection}/points",
            json={"ids": point_ids, "with_payload": payload_keys, "with_vector": False},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None, f"❌ Erreur Qdrant : {resp.text}"
        items = resp.json().get("result") or []
        return {it["id"]: (it.get("payload") or {}) for it in items if "id" in it}, None

    # ==========================================================================
    # ÉCRITURE : Mémoriser un fait explicitement
    # ==========================================================================

    @echo_tool
    async def update_meta_artifact(
        self,
        artifact_name: META_ARTIFACT_LITERAL = Field(
            ...,
            description=(
                "Registre cible exclusif : 'alignment_profile' (PACP : posture vers L'Utilisateur, psychologie, "
                "objectifs stratégiques et connaissances durables sur L'Utilisateur), 'learning_hypotheses' "
                "(PRAC : tactique technique Outils/Sous-Agents et calibrage d'efficience interne d'ECHO uniquement), "
                "ou 'writing_styles' (PACP/Rédacteur : style d'écriture propre de L'Utilisateur par destinataire/cadre "
                "avec marqueurs et courts extraits verbatim sans secrets, uniquement pour écrire en son nom)."
            ),
        ),
        memory_id: Optional[str] = Field(
            default=None,
            description=(
                "Optionnel en création (généré automatiquement avec le préfixe du registre : "
                "'pref_*' pour alignment_profile, 'learn_*' pour learning_hypotheses, "
                "'style_*' pour writing_styles ; un slug nu est préfixé automatiquement). "
                "OBLIGATOIRE en modification/promotion : réutiliser le memory_id exact préfixé "
                "(obtenu via search_meta_artifacts ou update_meta_artifact) sans doublon."
            ),
        ),
        fact: str = Field(
            ...,
            description="Énoncé autonome et dense à mémoriser (pour writing_styles : Cible/Cadre + Marqueurs + courts extraits verbatim).",
        ),
        importance: Literal["1", "2", "3", "4", "5"] = Field(
            ...,
            description="Niveau d'importance PGCU obligatoire de '1' (Trivial) à '5' (Axiome).",
        ),
        tags: Optional[list[str]] = Field(
            default=None,
            description="Liste optionnelle de 1 à 5 mots-clés courts (préservée si omise lors d'une mise à jour).",
        ),
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
    ) -> dict:
        """Consigne (création avec `memory_id` auto-généré si omis) ou met à jour (via son `memory_id` préfixé existant) un fait dans un Méta-Artéfact (`alignment_profile`, `learning_hypotheses` ou `writing_styles`) et retourne son `memory_id`."""
        events = EchoEvents(__event_emitter__)
        if not __user__ or not __user__.get("id") or not __metadata__:
            return wrap_tool_output(
                text="❌ Contexte manquant.",
                status={"status": "error", "error_code": "missing_context"},
            )

        user_id = __user__.get("id")
        chat_id = __metadata__.get("chat_id")
        lang = self._resolve_lang(user_id, __metadata__)

        if artifact_name not in META_ARTIFACT_NAMES:
            return wrap_tool_output(
                text=f"❌ Paramètre `artifact_name` invalide : {artifact_name}.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )
        if not isinstance(fact, str) or not fact.strip():
            return wrap_tool_output(
                text="❌ Paramètre `fact` vide ou invalide.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )

        try:
            imp_val = int(str(importance).strip())
            if imp_val not in (1, 2, 3, 4, 5):
                raise ValueError
        except (ValueError, TypeError):
            return wrap_tool_output(
                text="❌ Paramètre `importance` invalide. Valeurs autorisées : '1', '2', '3', '4', '5'.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )

        clean_memory_id, id_err = resolve_meta_memory_id(
            memory_id, artifact_name, fallback_text=fact
        )
        if id_err or not clean_memory_id:
            return wrap_tool_output(
                text=f"❌ {id_err}",
                status={"status": "error", "error_code": "invalid_memory_id"},
            )

        async with contextlib.aclosing(_StatusScope(events)) as st:
            await st.step(echo_i18n.t("echo.tool.memory.saving_meta_artifact", lang, artifact=artifact_name))
            try:
                # UUIDv5 déterministe (anti-doublons)
                point_id = build_meta_artifact_point_id(str(user_id), clean_memory_id)

                client = get_internal_http_client()
                ok, ensure_err = await EchoGeminiClient.ensure_meta_artifacts_collection(client)
                if not ok:
                    return wrap_tool_output(
                        text=f"❌ Erreur Qdrant : {ensure_err}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                # Préservation du score memory_importance maximal et des tags existants si tags=None
                existing_payload: dict[str, Any] = {}
                existed = False
                try:
                    existing_resp = await client.get(
                        f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/{point_id}",
                        timeout=self.valves.RECALL_TIMEOUT,
                    )
                    if existing_resp.status_code == 200:
                        existed = True
                        existing_payload = existing_resp.json().get("result", {}).get("payload", {}) or {}
                        existing_imp = int(existing_payload.get("memory_importance", 1))
                        imp_val = max(imp_val, existing_imp)
                except Exception:
                    pass

                # Vectorisation
                vector = await EchoGeminiClient.generate_embedding(
                    fact, "document", __user__, __metadata__, title=clean_memory_id
                )
                if not vector:
                    return wrap_tool_output(
                        text="❌ Échec vectorisation.",
                        status={"status": "error", "error_code": "embedding_failed"},
                    )

                if tags is None:
                    raw_existing_tags = existing_payload.get("tags") or []
                    final_tags = [str(t).strip() for t in raw_existing_tags if str(t).strip()]
                else:
                    final_tags = [str(t).strip() for t in tags if str(t).strip()][:8]

                point_payload = {
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "memory_id": clean_memory_id,
                    "summary": fact,
                    "artifact_name": artifact_name,
                    "memory_importance": imp_val,
                    "tags": final_tags,
                    "timestamp": int(time.time()),
                }
                upsert_payload = {"points": [{
                    "id": point_id, "vector": vector,
                    "payload": point_payload,
                }]}
                resp = await client.put(
                    f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points",
                    json=upsert_payload,
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if resp.status_code != 200:
                    return wrap_tool_output(
                        text=f"❌ Erreur Qdrant : {resp.text}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                imp_label = MEMORY_IMPORTANCE_LABELS.get(imp_val, str(imp_val))
                if self.valves.DEBUG_MODE:
                    print(f"[ECHO-MEMORY] ✅ save_memory : {clean_memory_id} inséré avec succès. (Tags: {final_tags}, Imp: {imp_val} - {imp_label})", flush=True)
                await st.done(echo_i18n.t("echo.tool.memory.index_done", lang))
                return wrap_tool_output(
                    text=(
                        f"✅ Souvenir `{clean_memory_id}` enregistré dans la base vectorielle "
                        f"(Niveau {imp_val} - {imp_label})."
                    ),
                    status={
                        "status": "success",
                        "memory_id": clean_memory_id,
                        "artifact_name": artifact_name,
                        "importance": imp_val,
                        "created": not existed,
                    },
                )

            except Exception as e:
                return wrap_tool_output(
                    text=f"❌ Erreur : {str(e)}",
                    status={"status": "error", "error_code": "internal_error"},
                )

    # ==========================================================================
    # LECTURE : Recherche sémantique
    # ==========================================================================

    @echo_tool
    async def search_meta_artifacts(
        self,
        query: Optional[str] = Field(
            default=None,
            description="Requête sémantique ciblée ; omettre pour une lecture globale ordonnée par importance et date.",
        ),
        artifact_name: Optional[META_ARTIFACT_LITERAL] = Field(
            default=None,
            description="Filtre de registre ('alignment_profile', 'learning_hypotheses', 'writing_styles') ; None pour consulter les 3.",
        ),
        limit: int = 20,
        start_date: str = "",
        end_date: str = "",
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
        __event_call__: Optional[Any] = None
    ) -> dict:
        """Recherche par similarité sémantique (`query` défini) ou lit par importance décroissante et date récente (`query` omis) les faits stockés dans les Méta-Artéfacts long-terme."""

        events = EchoEvents(__event_emitter__, __event_call__)
        if not __user__ or not __user__.get("id") or not __metadata__:
            return wrap_tool_output(
                text="❌ Contexte manquant.",
                status={"status": "error", "error_code": "missing_context"},
            )

        user_id = __user__.get("id")
        lang = self._resolve_lang(user_id, __metadata__)
        clean_query = query.strip() if isinstance(query, str) else ""
        if artifact_name is not None and artifact_name not in META_ARTIFACT_NAMES:
            return wrap_tool_output(
                text=f"❌ Paramètre `artifact_name` invalide : {artifact_name}.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )

        async with contextlib.aclosing(_StatusScope(events)) as st:
            try:
                client = get_internal_http_client()
                ok, ensure_err = await EchoGeminiClient.ensure_meta_artifacts_collection(client)
                if not ok:
                    return wrap_tool_output(
                        text=f"❌ Erreur Qdrant : {ensure_err}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                qdrant_filter: dict[str, Any] = {"must": [{"key": "user_id", "match": {"value": user_id}}]}
                if artifact_name:
                    qdrant_filter["must"].append({"key": "artifact_name", "match": {"value": artifact_name}})

                ts_start = self._parse_iso_date(start_date, False)
                ts_end = self._parse_iso_date(end_date, True)
                if ts_start or ts_end:
                    rng = {}
                    if ts_start:
                        rng["gte"] = ts_start
                    if ts_end:
                        rng["lte"] = ts_end
                    qdrant_filter["must"].append({"key": "timestamp", "range": rng})

                if clean_query:
                    # RECHERCHE SÉMANTIQUE
                    await st.step(echo_i18n.t("echo.tool.memory.semantic_search", lang))
                    vector = await EchoGeminiClient.generate_embedding(clean_query, "query", __user__, __metadata__)
                    if not vector:
                        return wrap_tool_output(
                            text="❌ Échec vectorisation.",
                            status={"status": "error", "error_code": "embedding_failed"},
                        )

                    search_payload = {
                        "vector": vector,
                        "limit": limit * 3,
                        "with_payload": True,
                        "score_threshold": 0.35,
                        "filter": qdrant_filter
                    }
                    resp = await client.post(
                        f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/search",
                        json=search_payload,
                        timeout=self.valves.RECALL_TIMEOUT,
                    )
                    if resp.status_code != 200:
                        return wrap_tool_output(
                            text=f"❌ Erreur Qdrant : {resp.text}",
                            status={"status": "error", "error_code": "qdrant_error"},
                        )
                    candidates = resp.json().get("result", [])

                    if not candidates:
                        await st.done(echo_i18n.t("echo.tool.memory.search_done", lang))
                        return wrap_tool_output(text="Aucun souvenir trouvé.", status={"status": "success", "results": []})

                    # --- RERANKING PAR IMPORTANCE ---
                    for r in candidates:
                        imp = int(r["payload"].get("memory_importance",
                                                   r["payload"].get("importance", 3)))
                        r["_weighted"] = r["score"] * MEMORY_IMPORTANCE_WEIGHTS.get(imp, 1.0)

                    reranked = sorted(
                        [r for r in candidates if r["_weighted"] >= self.valves.SCORE_THRESHOLD],
                        key=lambda x: x["_weighted"],
                        reverse=True
                    )[:limit]

                    if not reranked:
                        if self.valves.DEBUG_MODE:
                            print(f"[ECHO-MEMORY] search_memory : Aucun souvenir pour '{clean_query}' après reranking (seuil {self.valves.SCORE_THRESHOLD}).", flush=True)
                        await st.done(echo_i18n.t("echo.tool.memory.search_done", lang))
                        return wrap_tool_output(
                            text="Aucun souvenir pertinent après reranking.",
                            status={"status": "success", "results": []})

                    if self.valves.DEBUG_MODE:
                        print(f"[ECHO-MEMORY] search_memory : {len(reranked)} résultats retournés pour '{clean_query}' après reranking.", flush=True)

                    md = "🧠 **Souvenirs retrouvés (Recherche)**\n\n"
                    results: list[dict[str, Any]] = []
                    for r in reranked:
                        p = r["payload"]
                        imp = int(p.get("memory_importance", p.get("importance", 3)))
                        label = MEMORY_IMPORTANCE_LABELS.get(imp, "?")
                        results.append({
                            "memory_id": p.get("memory_id"),
                            "artifact_name": p.get("artifact_name"),
                            "importance": imp,
                            "score": round(r["_weighted"], 2),
                        })

                        ts = p.get("timestamp")
                        date_str = f" | {self._format_rag_ts(ts)}" if ts else ""

                        md += (
                            f"- **{p.get('memory_id', p.get('slug', 'Note'))}** "
                            f"[{label} / score: {r['_weighted']:.2f}{date_str}]\n"
                            f"  > {p.get('summary', '')}\n\n"
                        )

                    await st.done(echo_i18n.t("echo.tool.memory.search_done", lang))
                    return wrap_tool_output(
                        text=md,
                        status={"status": "success", "mode": "semantic", "count": len(reranked), "results": results},
                    )

                else:
                    # LECTURE GLOBALE ORDONNÉE PAR IMPORTANCE ET DATE
                    await st.step(echo_i18n.t("echo.tool.memory.global_read", lang))
                    scroll_payload = {
                        "filter": qdrant_filter,
                        "limit": max(limit, 200),
                        "with_payload": True,
                        "with_vector": False,
                    }
                    resp = await client.post(
                        f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/scroll",
                        json=scroll_payload,
                        timeout=self.valves.RECALL_TIMEOUT,
                    )
                    if resp.status_code != 200:
                        return wrap_tool_output(
                            text=f"❌ Erreur Qdrant : {resp.text}",
                            status={"status": "error", "error_code": "qdrant_error"},
                        )

                    points = resp.json().get("result", {}).get("points", [])
                    if not points:
                        await st.done(echo_i18n.t("echo.tool.memory.global_read_done", lang))
                        return wrap_tool_output(
                            text="La base vectorielle des souvenirs est actuellement vide pour ce contexte.",
                            status={"status": "success", "mode": "chronological", "results": []},
                        )

                    points.sort(
                        key=lambda p: (
                            int((p.get("payload") or {}).get("memory_importance", (p.get("payload") or {}).get("importance", 1))),
                            int((p.get("payload") or {}).get("timestamp", 0)),
                        ),
                        reverse=True,
                    )
                    points = points[:limit]

                    if self.valves.DEBUG_MODE:
                        print(f"[ECHO-MEMORY] read_memory_global : {len(points)} souvenirs trouvés pour {user_id}.", flush=True)

                    md = "### 🧠 Contenu de la Base Vectorielle (Lecture Globale)\n\n"
                    results = []
                    for p in points:
                        pay = p.get("payload", {})
                        ts = pay.get("timestamp")
                        date_str = f" | {self._format_rag_ts(ts)}" if ts else ""
                        pay_tags = pay.get('tags') or []
                        imp = int(pay.get("memory_importance", pay.get("importance", 1)))
                        label = MEMORY_IMPORTANCE_LABELS.get(imp, "?")
                        results.append({
                            "memory_id": pay.get("memory_id"),
                            "artifact_name": pay.get("artifact_name"),
                            "importance": imp,
                        })

                        md += (
                            f"- **{pay.get('memory_id', pay.get('slug', 'Note'))}** "
                            f"({pay.get('artifact_name', 'Global')}) | [{label}{date_str}] | `{', '.join(pay_tags)}`\n"
                            f"  > {pay.get('summary', '')}\n\n"
                        )

                    await st.done(echo_i18n.t("echo.tool.memory.global_read_done", lang))
                    return wrap_tool_output(
                        text=md,
                        status={"status": "success", "mode": "chronological", "count": len(points), "results": results},
                    )

            except Exception as e:
                return wrap_tool_output(
                    text=f"❌ Erreur : {str(e)}",
                    status={"status": "error", "error_code": "internal_error"},
                )

    # ==========================================================================
    # SUPPRESSION : Oublier un souvenir
    # ==========================================================================

    @echo_tool
    async def delete_meta_artifact_item(
        self,
        memory_id: str = Field(
            ...,
            description=(
                "OBLIGATOIRE. Identifiant exact préfixé du souvenir à supprimer "
                "(pref_*, learn_* ou style_*, obtenu via search_meta_artifacts "
                "ou update_meta_artifact)."
            ),
        ),
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
        __metadata__: Optional[dict] = None,
    ) -> dict:
        """Supprime définitivement un fait d'un Méta-Artéfact long-terme à partir de son `memory_id`."""
        events = EchoEvents(__event_emitter__)
        if not __user__ or not __user__.get("id"):
            return wrap_tool_output(
                text="❌ Erreur : Utilisateur non identifié.",
                status={"status": "error", "error_code": "missing_context"},
            )

        user_id = __user__.get("id")
        lang = self._resolve_lang(user_id, __metadata__)
        clean_memory_id, mem_err = validate_meta_memory_id_prefixed(memory_id)
        if mem_err or not clean_memory_id:
            return wrap_tool_output(
                text=f"❌ {mem_err}",
                status={"status": "error", "error_code": "invalid_memory_id"},
            )

        async with contextlib.aclosing(_StatusScope(events)) as st:
            await st.step(echo_i18n.t("echo.tool.memory.deleting_memory", lang, memory_id=clean_memory_id))
            try:
                point_id = build_meta_artifact_point_id(str(user_id), clean_memory_id)

                client = get_internal_http_client()
                ok, ensure_err = await EchoGeminiClient.ensure_meta_artifacts_collection(client)
                if not ok:
                    return wrap_tool_output(
                        text=f"❌ Erreur Qdrant : {ensure_err}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                delete_payload = {
                    "points": [point_id]
                }
                resp = await client.post(
                    f"{ECHO_QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/delete",
                    json=delete_payload,
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if resp.status_code != 200:
                    return wrap_tool_output(
                        text=f"❌ Erreur Qdrant : {resp.text}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                await st.done(echo_i18n.t("echo.tool.memory.delete_done", lang))
                if self.valves.DEBUG_MODE:
                    print(f"[ECHO-MEMORY] ✅ forget_memory : {clean_memory_id} supprimé avec succès.", flush=True)
                return wrap_tool_output(
                    text=f"✅ Souvenir `{clean_memory_id}` supprimé avec succès.",
                    status={"status": "success", "memory_id": clean_memory_id},
                )

            except Exception as e:
                return wrap_tool_output(
                    text=f"❌ Erreur : {str(e)}",
                    status={"status": "error", "error_code": "internal_error"},
                )

    # ==========================================================================
    # MÉMOIRE VECTORISÉE DE SESSION : Écriture + Lecture documentaire sur la session
    # ==========================================================================

    @echo_tool
    async def save_session_context(
        self,
        text: str,
        source_id: str,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
        __event_call__: Optional[Any] = None
    ) -> dict:
        """Vectorise et sauvegarde un texte (`text`) sous l'identifiant `source_id` dans la Mémoire Vectorielle de la session."""
        events = EchoEvents(__event_emitter__, __event_call__)
        if not __user__ or not __user__.get("id") or not __metadata__:
            return wrap_tool_output(
                text="❌ Contexte manquant.",
                status={"status": "error", "error_code": "missing_context"},
            )

        user_id = __user__.get("id")
        chat_id = __metadata__.get("chat_id")
        lang = self._resolve_lang(user_id, __metadata__)

        async with contextlib.aclosing(_StatusScope(events)) as st:
            # PURGE PRÉVENTIVE DES VECTEURS FANTÔMES (Data Leak)
            await st.step(echo_i18n.t("echo.tool.memory.cleaning_source", lang, source_id=source_id))
            await self.delete_session_context_source(source_id, __user__, __metadata__, __event_emitter__, __event_call__)

            await st.step(echo_i18n.t("echo.tool.memory.indexing_source", lang, source_id=source_id))

            try:
                nb_points, err = await EchoGeminiClient.index_text_in_ephemeral_rag(
                    distillate=text,
                    source_id=source_id,
                    uid=user_id,
                    chat_id=chat_id,
                    __user__=__user__,
                    __metadata__=__metadata__
                )
                if nb_points == 0:
                    return wrap_tool_output(
                        text=f"❌ Échec indexation Mémoire Vectorisée de Session ({source_id}) : {err}",
                        status={"status": "error", "error_code": "index_failed", "source_id": source_id},
                    )
                await st.done(echo_i18n.t("echo.tool.memory.index_done", lang))
                return wrap_tool_output(
                    text=f"✅ `{source_id}` indexé dans la Mémoire Vectorisée de Session ({nb_points} fragments).",
                    status={"status": "success", "source_id": source_id, "vectors": nb_points})
            except Exception as e:
                return wrap_tool_output(
                    text=f"❌ Erreur : {str(e)}",
                    status={"status": "error", "error_code": "internal_error"},
                )

    @echo_tool
    async def delete_session_context_source(
        self,
        source_id: str,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
        __event_call__: Optional[Any] = None
    ) -> dict:
        """Supprime tous les vecteurs associés à `source_id` dans la Mémoire Vectorielle de la session active."""
        events = EchoEvents(__event_emitter__, __event_call__)
        if not __user__ or not __user__.get("id") or not __metadata__:
            return wrap_tool_output(
                text="❌ Contexte manquant.",
                status={"status": "error", "error_code": "missing_context"},
            )

        user_id = __user__.get("id")
        chat_id = __metadata__.get("chat_id")
        lang = self._resolve_lang(user_id, __metadata__)

        async with contextlib.aclosing(_StatusScope(events)) as st:
            await st.step(echo_i18n.t("echo.tool.memory.deleting_source", lang, source_id=source_id))

            try:
                client = get_internal_http_client()
                must_filters = [
                    {"key": "user_id", "match": {"value": user_id}},
                    {"key": "chat_id", "match": {"value": chat_id}},
                    {"key": "source_id", "match": {"value": source_id}}
                ]

                # Isolation RAG : Si le caller est un sous-agent, il ne peut manipuler que ses propres créations.
                sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
                if sub_ctx.get("is_subagent") and sub_ctx.get("sub_sid"):
                    must_filters.append({"key": "sub_sid", "match": {"value": sub_ctx["sub_sid"]}})
                count_payload = {
                    "filter": {"must": must_filters}
                }
                count_resp = await client.post(
                    f"{ECHO_QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points/count",
                    json=count_payload,
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if count_resp.status_code != 200:
                    return wrap_tool_output(
                        text=f"Erreur de vérification Qdrant : {count_resp.text}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )

                count = count_resp.json().get("result", {}).get("count", 0)
                if count == 0:
                    return wrap_tool_output(
                        text=(
                            "❌ Échec : Source introuvable ou isolée dans une autre session. "
                            "Suppression inter-session bloquée par sécurité."
                        ),
                        status={"status": "error", "error_code": "source_not_found", "source_id": source_id},
                    )

                delete_payload = {
                    "filter": {"must": must_filters}
                }
                del_resp = await client.post(
                    f"{ECHO_QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points/delete",
                    json=delete_payload,
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if del_resp.status_code != 200:
                    return wrap_tool_output(
                        text=f"Erreur Qdrant : {del_resp.text}",
                        status={"status": "error", "error_code": "qdrant_error"},
                    )

                await st.done(echo_i18n.t("echo.tool.memory.source_deleted", lang, source_id=source_id))
                return wrap_tool_output(
                    text=f"Source purgée avec succès ({count} vecteurs supprimés).",
                    status={"status": "success", "source_id": source_id, "deleted_count": count},
                )

            except Exception as e:
                return wrap_tool_output(
                    text=f"Erreur lors de la suppression : {str(e)}",
                    status={"status": "error", "error_code": "internal_error"},
                )

    @echo_tool
    async def search_sessions_context(
        self,
        mode: Literal["inventory", "chronological", "semantic"],
        query: Optional[str] = None,
        certainty_level: Literal["BROAD", "STANDARD", "STRICT", "EXACT", "COSINE"] = "STANDARD",
        cosine_threshold: Optional[float] = None,
        sort_order: Optional[Literal["cosine_desc", "newest_first", "oldest_first"]] = None,
        source_id: Optional[str] = None,
        global_search: bool = False,
        tag: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        max_fragments: int = 10,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
        __event_call__: Optional[Any] = None
    ) -> dict:
        """Interroge la mémoire vectorielle de session (`global_search=False`) ou inter-sessions (`True`) selon `mode` : `inventory` (liste les `source_id`, leur nombre de fragments et leurs dates début/fin), `chronological` (lit les extraits par date `newest_first`/`oldest_first`), ou `semantic` (recherche par sens avec `query`, selon un palier `certainty_level` ou un seuil `cosine_threshold` si `certainty_level="COSINE"`)."""
        events = EchoEvents(__event_emitter__, __event_call__)
        if not __user__ or not __user__.get("id") or not __metadata__:
            return wrap_tool_output(
                text="❌ Contexte manquant.",
                status={"status": "error", "error_code": "missing_context"},
            )

        lang = echo_i18n.resolve_backend_lang(
            user_id=str(__user__.get("id") or ""),
            meta_vars=(__metadata__ or {}).get("variables")
            if isinstance(__metadata__, dict)
            else None,
        )

        # --- Validation stricte du contrat d'arguments (zéro repli défensif) ---
        if mode not in ("inventory", "chronological", "semantic"):
            return wrap_tool_output(
                text=(
                    f"❌ Paramètre 'mode' invalide ('{mode}'). "
                    "Valeurs autorisées : inventory, chronological, semantic."
                ),
                status={"status": "error", "error_code": "invalid_parameter"},
            )
        if max_fragments < 1:
            return wrap_tool_output(
                text="❌ Paramètre 'max_fragments' invalide : doit être >= 1.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )
        if sort_order is not None and sort_order not in ("cosine_desc", "newest_first", "oldest_first"):
            return wrap_tool_output(
                text=(
                    f"❌ Paramètre 'sort_order' invalide ('{sort_order}'). "
                    "Valeurs autorisées : cosine_desc, newest_first, oldest_first."
                ),
                status={"status": "error", "error_code": "invalid_parameter"},
            )

        certainty_map = {"BROAD": 0.34, "STANDARD": 0.52, "STRICT": 0.63, "EXACT": 0.81}
        c_min = 0.52
        threshold_label = ""

        if mode == "inventory":
            if query and query.strip():
                return wrap_tool_output(
                    text=(
                        "❌ Paramètre 'query' ABSOLUMENT INTERDIT avec mode='inventory' "
                        "(mode='semantic' REQUIS pour une requête textuelle)."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
            if sort_order is not None:
                return wrap_tool_output(
                    text="❌ Paramètre 'sort_order' ABSOLUMENT INTERDIT avec mode='inventory'.",
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
            if cosine_threshold is not None or certainty_level != "STANDARD":
                return wrap_tool_output(
                    text=(
                        "❌ Paramètres 'certainty_level' et 'cosine_threshold' "
                        "ABSOLUMENT INTERDITS hors mode='semantic'."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
        elif mode == "chronological":
            if query and query.strip():
                return wrap_tool_output(
                    text=(
                        "❌ Paramètre 'query' ABSOLUMENT INTERDIT avec mode='chronological' "
                        "(mode='semantic' REQUIS pour une requête textuelle)."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
            if sort_order == "cosine_desc":
                return wrap_tool_output(
                    text=(
                        "❌ sort_order='cosine_desc' ABSOLUMENT INTERDIT avec mode='chronological' "
                        "(valeurs autorisées : 'newest_first', 'oldest_first')."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
            if cosine_threshold is not None or certainty_level != "STANDARD":
                return wrap_tool_output(
                    text=(
                        "❌ Paramètres 'certainty_level' et 'cosine_threshold' "
                        "ABSOLUMENT INTERDITS hors mode='semantic'."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
        else:  # mode == "semantic"
            if not query or not query.strip():
                return wrap_tool_output(
                    text=(
                        "❌ Paramètre 'query' REQUIS en mode='semantic' "
                        "(modes sans 'query' : 'inventory', 'chronological')."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )
            if certainty_level == "COSINE":
                if cosine_threshold is None or not (0.0 <= float(cosine_threshold) <= 1.0):
                    return wrap_tool_output(
                        text=(
                            "❌ Paramètre 'cosine_threshold' (dans [0.0, 1.0]) REQUIS "
                            "lorsque certainty_level='COSINE'."
                        ),
                        status={"status": "error", "error_code": "invalid_parameter"},
                    )
                c_min = float(cosine_threshold)
                threshold_label = f"COSINE ({c_min:.2f})"
            elif certainty_level in certainty_map:
                if cosine_threshold is not None:
                    return wrap_tool_output(
                        text=(
                            "❌ Incohérence : certainty_level='COSINE' REQUIS lorsque 'cosine_threshold' "
                            "est défini (sinon 'cosine_threshold' DOIT être omis)."
                        ),
                        status={"status": "error", "error_code": "invalid_parameter"},
                    )
                c_min = certainty_map[certainty_level]
                threshold_label = f"{certainty_level} ({c_min:.2f})"
            else:
                return wrap_tool_output(
                    text=(
                        f"❌ Paramètre 'certainty_level' invalide ('{certainty_level}'). "
                        "Valeurs autorisées : BROAD, STANDARD, STRICT, EXACT, COSINE."
                    ),
                    status={"status": "error", "error_code": "invalid_parameter"},
                )

        ts_start = self._parse_iso_date(start_date, False)
        if start_date and start_date.strip() and ts_start is None:
            return wrap_tool_output(
                text=f"❌ Format 'start_date' invalide ('{start_date}'). Format ISO attendu : YYYY-MM-DD.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )
        ts_end = self._parse_iso_date(end_date, True)
        if end_date and end_date.strip() and ts_end is None:
            return wrap_tool_output(
                text=f"❌ Format 'end_date' invalide ('{end_date}'). Format ISO attendu : YYYY-MM-DD.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )
        if ts_start is not None and ts_end is not None and ts_start > ts_end:
            return wrap_tool_output(
                text="❌ Plage temporelle invalide : 'start_date' est postérieure à 'end_date'.",
                status={"status": "error", "error_code": "invalid_parameter"},
            )

        user_id = __user__.get("id")
        chat_id = __metadata__.get("chat_id")
        chan_ctx = resolve_active_channel_context(user_id, chat_id, __metadata__)
        is_echo0_channel = bool(chan_ctx and chan_ctx.get("role") == "echo_0" and chan_ctx.get("channel_id"))
        is_partner_channel = bool(chan_ctx and chan_ctx.get("role") == "echo_partner" and chan_ctx.get("channel_id"))
        qdrant_user_id = user_id

        matching_chat_ids = None
        if is_echo0_channel:
            # Cloisonnement MPSI strict : Écho #0 interroge uniquement le canal courant
            global_search = False
            chat_id = chan_ctx["channel_id"]
        elif is_partner_channel and not global_search and not (tag and tag.strip()):
            # Périmètre local Partenaire : lecture seule du RAG de session du canal (indexé sous master_uid)
            qdrant_user_id = chan_ctx.get("master_uid") or user_id
            chat_id = chan_ctx["channel_id"]
        elif tag and tag.strip():
            clean_tag = tag.strip()
            try:
                matching_chats = await Chats.get_chat_list_by_user_id_and_tag_name(
                    user_id=qdrant_user_id, tag_name=clean_tag, skip=0, limit=100
                ) if Chats and hasattr(Chats, "get_chat_list_by_user_id_and_tag_name") else []
                matching_chat_ids = [c.id for c in matching_chats]
                if not matching_chat_ids:
                    return wrap_tool_output(
                        text=f"Aucune conversation associée au tag '{clean_tag}' n'a été trouvée.",
                        status={"status": "success", "results": []})
            except Exception as e:
                return wrap_tool_output(
                    text=f"❌ Erreur résolution du tag '{clean_tag}': {str(e)}",
                    status={"status": "error", "error_code": "tag_resolution_failed"},
                )

        scope = "globale" if global_search else "locale"

        try:
            sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
            client = get_internal_http_client()
            must_filters = [{"key": "user_id", "match": {"value": qdrant_user_id}}]
            if matching_chat_ids is not None:
                must_filters.append({"key": "chat_id", "match": {"any": matching_chat_ids}})
                scope = f"filtrée sur tag '{tag.strip()}' ({len(matching_chat_ids)} chats)"
            elif not global_search:
                must_filters.append({"key": "chat_id", "match": {"value": chat_id}})
                active_ids = await EchoCompactionEngine.load_active_branch_ids(chat_id)
                if active_ids:
                    must_filters.append(build_branch_rag_filter(active_ids))
            if source_id and source_id.strip():
                must_filters.append({"key": "source_id", "match": {"value": source_id.strip()}})
            if sub_ctx and sub_ctx.get("is_subagent") and sub_ctx.get("sub_sid"):
                must_filters.append({
                    "should": [
                        {"is_empty": {"key": "sub_sid"}},
                        {"key": "sub_sid", "match": {"value": sub_ctx["sub_sid"]}},
                    ]
                })

            if ts_start is not None or ts_end is not None:
                rng = {}
                if ts_start is not None:
                    rng["gte"] = ts_start
                if ts_end is not None:
                    rng["lte"] = ts_end
                must_filters.append({"key": "timestamp", "range": rng})

            # --- MODE 1 : INVENTAIRE DES SOURCES ---
            if mode == "inventory":
                await events.status(echo_i18n.t("echo.tool.memory.rag_inventory", lang, scope=scope))
                max_pages = 16 if (global_search or matching_chat_ids is not None) else None
                pts, truncated, err = await self._scroll_session_headers(
                    client, COLLECTION_SESSION_RAG, must_filters,
                    ["source_id", "timestamp", "chunk_index", "tags"],
                    max_pages=max_pages,
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if err:
                    return wrap_tool_output(
                        text=err,
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                if not pts:
                    await events.status(echo_i18n.t("echo.tool.memory.rag_inventory_done", lang), done=True)
                    return wrap_tool_output(text="Aucune ressource indexée trouvée.", status={"status": "success", "results": []})

                sources: dict = {}
                tags_set = set()
                for p in pts:
                    pid = p.get("id")
                    pay = p.get("payload") or {}
                    for t in (pay.get("tags") or []):
                        tags_set.add(t)
                    sid = pay.get("source_id")
                    if not sid:
                        continue
                    ts = pay.get("timestamp") or 0
                    cidx = pay.get("chunk_index") or 0
                    ord_key = (ts, cidx)
                    if sid not in sources:
                        sources[sid] = {
                            "count": 1,
                            "min_key": ord_key, "min_ts": ts, "oldest_id": pid,
                            "max_key": ord_key, "max_ts": ts, "newest_id": pid,
                        }
                    else:
                        entry = sources[sid]
                        entry["count"] += 1
                        if ord_key < entry["min_key"]:
                            entry["min_key"], entry["min_ts"], entry["oldest_id"] = ord_key, ts, pid
                        if ord_key >= entry["max_key"]:
                            entry["max_key"], entry["max_ts"], entry["newest_id"] = ord_key, ts, pid

                boundary_ids = list({
                    bid for s in sources.values()
                    for bid in (s["oldest_id"], s["newest_id"]) if bid is not None
                })
                hydrated, err = await self._fetch_session_points(
                    client, COLLECTION_SESSION_RAG, boundary_ids, ["text"],
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if err:
                    return wrap_tool_output(
                        text=err,
                        status={"status": "error", "error_code": "qdrant_error"},
                    )

                def _preview(pt_id: Any) -> str:
                    raw = (hydrated.get(pt_id) or {}).get("text", "")
                    clean = raw[:120].replace("\n", " ").strip()
                    return f"{clean}..." if len(raw) > 120 else clean

                trunc_note = " *(plafonné aux 4096 premiers fragments)*" if truncated else ""
                md = f"### 🧠 Inventaire RAG Session ({scope}){trunc_note}\n\n"
                md += "**Sources indexées (`source_id`) :**\n"
                for sid, data in sorted(sources.items(), key=lambda x: x[1]["max_ts"], reverse=True):
                    cnt = data["count"]
                    min_str = self._format_rag_ts(data["min_ts"])
                    max_str = self._format_rag_ts(data["max_ts"])
                    if cnt == 1 or data["oldest_id"] == data["newest_id"]:
                        md += f"- **`{sid}`** — **{cnt} fragment** | [{max_str}] : _{_preview(data['newest_id'])}_\n"
                    else:
                        md += (
                            f"- **`{sid}`** — **{cnt} fragments** | du **{min_str}** au **{max_str}**\n"
                            f"  - Plus ancien [{min_str}] : _{_preview(data['oldest_id'])}_\n"
                            f"  - Plus récent [{max_str}] : _{_preview(data['newest_id'])}_\n"
                        )
                md += f"\n**Tags détectés :** `{', '.join(sorted(tags_set))}`"
                await events.status(echo_i18n.t("echo.tool.memory.rag_inventory_done", lang), done=True)
                return wrap_tool_output(
                    text=md,
                    status={"status": "success", "mode": "inventory", "sources_count": len(sources)},
                )

            # --- MODE 2 : LECTURE CHRONOLOGIQUE ---
            if mode == "chronological":
                effective_order = sort_order or "newest_first"
                await events.status(echo_i18n.t("echo.tool.memory.rag_chronological", lang, scope=scope, order=effective_order))
                max_pages = 16 if (global_search or matching_chat_ids is not None) else None
                pts, truncated, err = await self._scroll_session_headers(
                    client, COLLECTION_SESSION_RAG, must_filters,
                    ["source_id", "timestamp", "chunk_index"],
                    max_pages=max_pages,
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if err:
                    return wrap_tool_output(
                        text=err,
                        status={"status": "error", "error_code": "qdrant_error"},
                    )
                if not pts:
                    await events.status(echo_i18n.t("echo.tool.memory.rag_chronological_done", lang), done=True)
                    return wrap_tool_output(text="Aucune information trouvée.", status={"status": "success", "results": []})

                if effective_order == "oldest_first":
                    pts.sort(key=lambda p: ((p.get("payload") or {}).get("timestamp") or 0, (p.get("payload") or {}).get("chunk_index") or 0))
                else:
                    pts.sort(key=lambda p: (-((p.get("payload") or {}).get("timestamp") or 0), (p.get("payload") or {}).get("chunk_index") or 0))

                candidate_pts = pts[: max_fragments * 2]
                hydrated, err = await self._fetch_session_points(
                    client, COLLECTION_SESSION_RAG,
                    [p["id"] for p in candidate_pts if "id" in p],
                    ["source_id", "timestamp", "text"],
                    timeout=self.valves.RECALL_TIMEOUT,
                )
                if err:
                    return wrap_tool_output(
                        text=err,
                        status={"status": "error", "error_code": "qdrant_error"},
                    )

                ordered_candidates = [
                    {"id": p["id"], "payload": hydrated.get(p["id"], p.get("payload") or {})}
                    for p in candidate_pts if p.get("id") in hydrated
                ]
                selected = self._deduplicate_snippets(ordered_candidates, max_fragments)
                if not selected:
                    return wrap_tool_output(text="Aucune information trouvée.", status={"status": "success", "results": []})

                total_lbl = f"{len(pts)}+" if truncated else str(len(pts))
                md = f"### 📖 Lecture chronologique RAG ({scope} | tri: {effective_order} | {len(selected)} sur {total_lbl} fragments)\n\n"
                for item in selected:
                    pay = item["payload"]
                    src = pay.get("source_id", "Inconnu")
                    ts_str = self._format_rag_ts(pay.get("timestamp"))
                    md += f"**Source `{src}` [{ts_str}]**\n> {pay.get('text', '')}\n\n"
                await events.status(echo_i18n.t("echo.tool.memory.rag_chronological_done", lang), done=True)
                return wrap_tool_output(
                    text=md,
                    status={"status": "success", "mode": "chronological", "count": len(selected)},
                )

            # --- MODE 3 : RECHERCHE SÉMANTIQUE ---
            effective_order = sort_order or "cosine_desc"
            await events.status(echo_i18n.t("echo.tool.memory.rag_session_search", lang, scope=scope))
            vector = await EchoGeminiClient.generate_embedding(query, "query", __user__, __metadata__)
            if not vector:
                return wrap_tool_output(
                    text="❌ Échec vectorisation.",
                    status={"status": "error", "error_code": "embedding_failed"},
                )

            search_payload = {
                "vector": vector,
                "limit": max_fragments * 2,
                "with_payload": True,
                "score_threshold": c_min,
                "filter": {"must": must_filters},
            }
            resp = await client.post(
                f"{ECHO_QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points/search",
                json=search_payload,
                timeout=self.valves.RECALL_TIMEOUT,
            )
            if resp.status_code == 404:
                return wrap_tool_output(text="Aucune information trouvée.", status={"status": "success", "results": []})
            if resp.status_code != 200:
                return wrap_tool_output(
                    text=f"❌ Erreur Qdrant : {resp.text}",
                    status={"status": "error", "error_code": "qdrant_error"},
                )

            results = [r for r in (resp.json().get("result") or []) if r.get("score", 0.0) >= c_min]
            if not results:
                return wrap_tool_output(text="Aucune information trouvée.", status={"status": "success", "results": []})

            if effective_order == "newest_first":
                results.sort(key=lambda x: (-((x.get("payload") or {}).get("timestamp") or 0), (x.get("payload") or {}).get("chunk_index") or 0))
            elif effective_order == "oldest_first":
                results.sort(key=lambda x: ((x.get("payload") or {}).get("timestamp") or 0, (x.get("payload") or {}).get("chunk_index") or 0))
            else:
                results.sort(key=lambda x: x.get("score", 0.0), reverse=True)

            selected = self._deduplicate_snippets(results, max_fragments)
            md = f"### 📖 Extraits RAG trouvés ({scope} | seuil: {threshold_label} | tri: {effective_order})\n\n"
            for r in selected:
                pay = r["payload"]
                src = pay.get("source_id", "Inconnu")
                ts_str = self._format_rag_ts(pay.get("timestamp"))
                md += f"**Source `{src}` (Score: {r.get('score', 0.0):.2f} | {ts_str})**\n> {pay.get('text', '')}\n\n"

            await events.status(echo_i18n.t("echo.tool.memory.rag_search_done", lang), done=True)
            return wrap_tool_output(
                text=md,
                status={"status": "success", "mode": "semantic", "count": len(selected)},
            )

        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur : {str(e)}",
                status={"status": "error", "error_code": "internal_error"},
            )
