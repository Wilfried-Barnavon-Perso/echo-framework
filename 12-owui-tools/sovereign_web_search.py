# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Sovereign Web Search
author: Wilfried BARNAVON
version: 6.37.0.2
description: Composant système interne : ECHO Sovereign Web Search.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.2: Internationalisation i18n (echo_i18n) des statuts utilisateur web search et deep research.
# 6.37.0.1: Résolution dynamique de la langue par défaut dans search_web via echo_i18n (fr-FR/en-US/es-ES/de-DE/it-IT/pt-PT/all).
# 6.33.1.1: Adoption de ECHO_MODEL_THINKING_LITERAL (défaut "MODEL_PROMETHEUS:medium") pour target_model_key dans delegate_deep_research avec renvoi vers tool_advisor.
# 6.31.0.1: Généralisation wrap_tool_output (-> dict), warning no_result et error_code sur les 3 outils.
# 6.23.0.1: Ajout de sub_sid, cohort_id, allowed_tools et propagation hiérarchique (parent_sid, group_id, depth+1) dans delegate_deep_research.

import httpx
import sys
from typing import Optional, Any, Literal, List
from pydantic import BaseModel, Field

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")
from echo_events import EchoEvents
from echo_core import wrap_tool_output, echo_tool
from echo_constants import (
    ECHO_AUTONOMOUS_MAX_TURNS,
    ECHO_AUTONOMOUS_TIMEOUT_SEC,
    ECHO_MODEL_THINKING_LITERAL,
    ECHO_SEARXNG_BASE_URL,
    ECHO_SUBAGENT_CONTEXT,
    ECHO_USER_AGENT,
)
from echo_paths import sanitize_echo_id
try:
    from echo_i18n import (
        BCP47_BY_LANG,
        normalize_lang,
        resolve_backend_lang,
        resolve_user_locale_tz,
        t,
    )
except ImportError:
    BCP47_BY_LANG = {"fr": "fr-FR", "en": "en-US"}

    def normalize_lang(raw: Optional[str], default: str = "en") -> str:
        return default

    def resolve_backend_lang(request: Any = None, user_id: Optional[str] = None, meta_vars: Optional[dict] = None) -> str:
        return "fr"

    def resolve_user_locale_tz(
        user_id: Optional[str],
        meta_vars: Optional[dict] = None,
    ) -> tuple[str, str]:
        return ("en-US", "UTC")

    def t(key: str, lang: Optional[str] = None, **kwargs: Any) -> str:
        return key
from echo_prompts import SYS_SEARCH_STATIC
from echo_state_manager import EchoStateManager
from echo_subagent_hub import (
    EchoSubagentController,
    get_subagent_system_prompt,
    resolve_updated_allowed_tools,
    validate_or_create_sub_sid,
)


def _clean_snippet(text: Any) -> str:
    return str(text or "").replace("<b>", "").replace("</b>", "").strip()


def _extract_answer_text(ans: Any) -> tuple[str, Optional[str]]:
    """Extrait le texte et le lien optionnel d'une entrée answers SearXNG (Answer, Translations, WeatherAnswer)."""
    if not isinstance(ans, dict):
        return _clean_snippet(ans), None
    link = ans.get("url")
    txt = _clean_snippet(ans.get("answer"))
    if txt:
        return txt, link
    if isinstance(ans.get("translations"), list):
        parts = [_clean_snippet(t.get("text")) for t in ans["translations"] if isinstance(t, dict) and t.get("text")]
        return "; ".join(p for p in parts if p), link
    cur = ans.get("current")
    if isinstance(cur, dict):
        summary = _clean_snippet(cur.get("summary") or f"{cur.get('location', '')}: {cur.get('temperature', '')} ({cur.get('condition', '')})")
        fc_parts = []
        for fc in (ans.get("forecasts") or [])[:3]:
            if isinstance(fc, dict) and fc.get("summary"):
                dt = str(fc.get("datetime") or "")[:16]
                fc_parts.append(f"{dt}: {_clean_snippet(fc['summary'])}" if dt else _clean_snippet(fc["summary"]))
        svc = _clean_snippet(ans.get("service"))
        if svc:
            summary += f" [via {svc}]"
        if fc_parts:
            summary += " | Prévisions : " + " ; ".join(fc_parts)
        return summary, link
    return "", link


def _format_searxng_payload(data: dict, max_results: int, is_sub_agent: bool) -> Optional[str]:
    """Formate les réponses directes, infoboxes et résultats fusionnés SearXNG en Markdown."""
    sections = []

    # 1. Réponses directes (calculs, devises, conversions, traductions, météo)
    answer_lines = []
    for ans in data.get("answers", [])[:3]:
        txt, link = _extract_answer_text(ans)
        if txt:
            answer_lines.append(f"- {txt}" + (f" ([Source]({link}))" if link else ""))
    if answer_lines:
        sections.append("### ⚡ Réponses directes\n" + "\n".join(answer_lines))

    # 2. Infoboxes (Wikipédia, Wikidata)
    infobox_blocks = []
    for ib in data.get("infoboxes", [])[:2]:
        if not isinstance(ib, dict):
            continue
        title = _clean_snippet(ib.get("infobox") or "Fiche synthétique")
        urls = ib.get("urls") if isinstance(ib.get("urls"), list) else []
        first_url = urls[0].get("url") if urls and isinstance(urls[0], dict) else None
        link = ib.get("id") or first_url or "#"
        engine = ib.get("engine") or "infobox"
        extract = _clean_snippet(ib.get("content"))
        attrs = []
        for attr in (ib.get("attributes") or [])[:6]:
            if isinstance(attr, dict) and attr.get("label") and attr.get("value"):
                attrs.append(f"{_clean_snippet(attr['label'])}: {_clean_snippet(attr['value'])}")
        block = f"- **[{title}]({link})** (via {engine})"
        if extract:
            block += f"\n  _{extract}_"
        if attrs:
            block += f"\n  `{' | '.join(attrs)}`"
        infobox_blocks.append(block)
    if infobox_blocks:
        sections.append("### 📌 Fiches de référence\n" + "\n\n".join(infobox_blocks))

    # 3. Résultats web ordonnés et dédupliqués
    results = data.get("results", [])[:max_results]
    formatted_results = []
    for i, r in enumerate(results, 1):
        title = _clean_snippet(r.get("title")) or "Sans titre"
        snippet = _clean_snippet(r.get("content"))
        link = r.get("url", "#")
        engines_list = r.get("engines")
        if isinstance(engines_list, list) and engines_list:
            via = ", ".join(str(e) for e in engines_list)
        else:
            via = str(r.get("engine") or "web")
        pub_raw = r.get("publishedDate")
        date_str = f" — {str(pub_raw)[:10]}" if pub_raw else ""
        entry = f"{i}. **[{title}]({link})** (via {via}{date_str})"
        if snippet:
            entry += f"\n   _{snippet}_"
        formatted_results.append(entry)
    if formatted_results:
        sections.append("\n\n".join(formatted_results))

    if not sections:
        return None

    output = "## 🔎 Résultats de recherche Web\n\n" + "\n\n".join(sections)
    suggestions = data.get("suggestions", [])
    if is_sub_agent and suggestions:
        output += f"\n\n💡 **Suggestions :** {', '.join(str(s) for s in suggestions[:5])}"
    return output


class Tools:
    class Valves(BaseModel):
        pass

    class UserValves(BaseModel):
        MAX_RESULTS: int = Field(default=8, description="Nombre de résultats web à extraire.")

    def __init__(self):
        self.valves = self.Valves()
        self.user_valves = self.UserValves()

    @echo_tool
    async def search_instant_answer(
        self,
        query: str,
        __user__: dict = {},
        __event_emitter__: Any = None,
        __metadata__: dict = {},
    ) -> dict:
        """Obtient une définition encyclopédique, biographie ou fait statique via le moteur de réponses instantanées (hors actualité)."""
        events = EchoEvents(__event_emitter__)
        raw_uid = (__user__ or {}).get("id") if isinstance(__user__, dict) else None
        uid = raw_uid if raw_uid and raw_uid != "system" else None
        meta_vars = (__metadata__ or {}).get("variables") if isinstance(__metadata__, dict) else None
        lang = resolve_backend_lang(user_id=uid, meta_vars=meta_vars)
        await events.status(t("echo.tool.web_search.instant_answer", lang, query=query))
        
        url = f"https://api.duckduckgo.com/?q={query}&format=json&no_html=1&skip_disambig=1"
        headers = {"User-Agent": ECHO_USER_AGENT}
        
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(url, headers=headers)
                data = resp.json()
                
                answer = data.get("AbstractText", "")
                source_url = data.get("AbstractURL", "")
                
                if not answer and data.get("Answer"):
                    answer = data.get("Answer")
                
                if answer:
                    output = f"**Source : DuckDuckGo / {data.get('DefinitionSource', 'Wikipédia')}**\n\n{answer}"
                    if source_url: output += f"\n\n[Lire la suite]({source_url})"
                    return wrap_tool_output(text=output, status={"status": "success"})
                
                return wrap_tool_output(
                    text="⚠️ Aucune réponse instantanée disponible.",
                    status={"status": "warning", "reason": "no_result"},
                )
        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur DDG: {str(e)}",
                status={"status": "error", "error_code": "search_error"},
            )

    @echo_tool
    async def search_web(
        self,
        query: str,
        categories: Optional[Literal[
            'general', 'it', 'science', 'images', 'videos', 'social media',
            'news', 'music', 'map', 'files', 'movies', 'weather'
        ]] = None,
        time_range: Optional[Literal['day', 'week', 'month', 'year']] = None,
        language: Optional[Literal['fr-FR', 'en-US', 'es-ES', 'de-DE', 'it-IT', 'pt-PT', 'all']] = None,
        safesearch: int = 1,
        engines: Optional[str] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None
    ) -> dict:
        """Exécute une recherche web rapide via le Méta-moteur de recherche et retourne des extraits et URLs (max 2 appels parallèles ; définir `time_range` pour le récent)."""
        events = EchoEvents(__event_emitter__)
        u_valves = __user__.get("valves", self.UserValves()) if __user__ else self.UserValves()
        raw_uid = (__user__ or {}).get("id") if isinstance(__user__, dict) else None
        uid = raw_uid if raw_uid and raw_uid != "system" else None
        meta_vars = (__metadata__ or {}).get("variables") if isinstance(__metadata__, dict) else None
        lang = resolve_backend_lang(user_id=uid, meta_vars=meta_vars)
        await events.status(t("echo.tool.web_search.searxng_search", lang, query=query))

        if not language:
            user_locale, _ = resolve_user_locale_tz(uid, meta_vars)
            eff_lang = BCP47_BY_LANG.get(normalize_lang(user_locale), "en-US")
        else:
            eff_lang = language

        params = {
            "q": query,
            "format": "json",
            "language": eff_lang,
            "safesearch": safesearch
        }
        if categories:
            params["categories"] = categories
        if time_range:
            params["time_range"] = time_range
        if engines:
            cleaned_engines = ",".join(e.strip() for e in engines.split(",") if e.strip())
            if cleaned_engines:
                params["engines"] = cleaned_engines

        url = f"{ECHO_SEARXNG_BASE_URL}/search"
        headers = {"User-Agent": ECHO_USER_AGENT}

        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(url, data=params, headers=headers)
                if resp.status_code != 200:
                    return wrap_tool_output(
                        text=(
                            f"❌ SearxNG indisponible ({resp.status_code}). "
                            "Le Système DOIT vérifier le conteneur Docker."
                        ),
                        status={"status": "error", "error_code": "missing_query"},
                    )

                data = resp.json()
                is_sub_agent = __metadata__.get("_is_deep_research_agent", False)
                output = _format_searxng_payload(data, u_valves.MAX_RESULTS, is_sub_agent)
                if not output:
                    unresponsive = data.get("unresponsive_engines") or []
                    err_note = ""
                    if unresponsive:
                        pairs = [f"{item[0]} ({item[1]})" for item in unresponsive[:5] if isinstance(item, (list, tuple)) and len(item) >= 2]
                        if pairs:
                            err_note = f" Moteurs en échec : {', '.join(pairs)}."
                    base_msg = (
                        "⚠️ Requête sans réponse. Altération des mots-clés requise."
                        if is_sub_agent
                        else "⚠️ Aucun résultat trouvé pour cette requête."
                    )
                    await events.status(t("echo.tool.web_search.no_result", lang), done=True)
                    return wrap_tool_output(
                        text=base_msg + err_note,
                        status={"status": "warning", "reason": "no_result"},
                    )

                await events.status(t("echo.tool.web_search.done", lang), done=True)
                return wrap_tool_output(text=output, status={"status": "success"})
        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur SearxNG: {str(e)}",
                status={"status": "error", "error_code": "search_error"},
            )

    @echo_tool
    async def delegate_deep_research(
        self,
        query: str,
        engines: Optional[str] = Field(
            default=None,
            description="Moteurs cibles séparés par des virgules (ex: 'google scholar,semantic scholar,wikipedia')."
        ),
        target_model_key: ECHO_MODEL_THINKING_LITERAL = "MODEL_PROMETHEUS:medium",
        sub_sid: Optional[str] = None,
        cohort_id: Optional[str] = None,
        allowed_tools: Optional[List[str]] = None,
        __user__: dict = {},
        __chat_id__: str = "",
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None
    ) -> dict:
        """Délègue une investigation web complexe et multi-sources à un sous-agent de recherche profonde multi-tours. Consulter `tool_advisor` pour adapter le couple `modèle:thinking_level` à la complexité de la recherche."""
        events = EchoEvents(__event_emitter__, __event_call__)
        user_id = __user__.get("id", "system")
        chat_id = __chat_id__ or (__metadata__ or {}).get("chat_id") or ""
        meta_vars = (__metadata__ or {}).get("variables") if isinstance(__metadata__, dict) else None
        lang = resolve_backend_lang(user_id=user_id if user_id != "system" else None, meta_vars=meta_vars)
        
        await events.status(t("echo.tool.web_search.deep_research_init", lang, query=query))
        
        sid = validate_or_create_sub_sid(sub_sid=sub_sid, prefix="thread_deepresearch")

        parent_ctx = ECHO_SUBAGENT_CONTEXT.get() or {}
        if parent_ctx.get("is_subagent"):
            parent_sid = parent_ctx.get("sub_sid")
            depth = int(parent_ctx.get("depth") or 1) + 1
            group_id = parent_ctx.get("group_id")
        else:
            parent_sid = None
            depth = 1
            group_id = None

        if cohort_id and str(cohort_id).strip():
            clean_cid = sanitize_echo_id(str(cohort_id).strip(), fallback="cohort").replace("_", "-")
            norm_gid = clean_cid if clean_cid.startswith("phx_") else f"phx_{clean_cid}"
            if (not parent_ctx.get("is_subagent")) or (not group_id):
                group_id = norm_gid

        default_allowed = ["search_web", "search_instant_answer", "search_maps", "wait_timer", "delegate_web_browsing"]
        eff_allowed = (
            resolve_updated_allowed_tools(default_allowed, allowed_tools)
            if allowed_tools is not None
            else default_allowed
        )
        state = EchoStateManager(user_id=user_id, chat_id=chat_id)
        eff_system_prompt = (
            None
            if (sub_sid and get_subagent_system_prompt(state, sid))
            else SYS_SEARCH_STATIC
        )
        
        # Injection du flag de suppression d'UI pour maps et flag d'agent de recherche
        child_metadata = {**(__metadata__ or {}), "_echo_suppress_map_ui": True, "_is_deep_research_agent": True}
        
        await events.status(t("echo.tool.web_search.deep_research_exploring", lang))
        
        # Injection de la contrainte de moteurs de recherche dans la tâche
        augmented_query = query
        if engines:
            augmented_query += f"\n\n[INSTRUCTION SYSTÈME : Le Modèle DOIT restreindre ses recherches aux moteurs suivants via l'argument 'engines' des outils : {engines}]"
        
        # Exécution
        result = await EchoSubagentController.run_or_resume(
            user_id=user_id,
            chat_id=chat_id,
            task=augmented_query,
            system_prompt=eff_system_prompt,
            skill_id=None,
            sub_sid=sid,
            target_model_key=target_model_key,
            allowed_tools=eff_allowed,
            slice_max_turns=ECHO_AUTONOMOUS_MAX_TURNS,
            slice_timeout_sec=ECHO_AUTONOMOUS_TIMEOUT_SEC,
            autonomous_slice=True,
            engine="deep_research",
            group_id=group_id,
            role_name="Recherche Profonde",
            parent_sid=parent_sid,
            depth=depth,
            __user__=__user__,
            __metadata__=child_metadata,
            __event_emitter__=__event_emitter__,
            __event_call__=__event_call__,
        )

        # Nettoyage de la session Playwright éventuelle uniquement (conservation du thread pour l'UI)
        try:
            from echo_browser_lib import EchoBrowserLib
            await EchoBrowserLib(10, sid, user_id).reset_session()
        except Exception:
            pass
            
        r_st = (
            str((result.get("status") or {}).get("status") or "success")
            if isinstance(result, dict)
            else "success"
        )
        if r_st == "error":
            await events.status(t("echo.tool.web_search.deep_research_failed", lang), done=True)
            return result
        if r_st == "checkpoint":
            await events.status(t("echo.tool.web_search.deep_research_checkpoint", lang), done=True)
            return result
        await events.status(t("echo.tool.web_search.deep_research_done", lang), done=True)
        if isinstance(result, dict):
            return result
        return wrap_tool_output(text=str(result), status={"status": "success", "sub_sid": sid})
