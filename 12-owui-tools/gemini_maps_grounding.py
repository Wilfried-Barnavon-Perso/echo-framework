# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Maps Grounding
author: Wilfried BARNAVON
version: 6.37.0.1
description: Composant système interne : ECHO Maps Grounding.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Internationalisation echo_i18n des statuts et titre/lang EchoUI.map_viewer.
# 6.33.1.1: Migration de search_maps vers ECHO_THINKING_FAST_UTILITY (get_generation_config et call_cascade).
# 6.31.0.1: Normalisation error_code/warning dans wrap_tool_output de search_maps.
# 5.233.0.1: Décoration @echo_tool sur search_places_and_routes et simplification des retours wrap_tool_output.
# 5.229.0.0: Compression radicale des docstrings (externalisation vers tool_guides).

import sys
from typing import Any, Tuple, Union
from pydantic import BaseModel, Field

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")
from echo_events import EchoEvents
import echo_i18n
from echo_core import wrap_tool_output, echo_tool
from echo_gemini_client import EchoGeminiClient
from echo_ui import EchoUI
from echo_constants import (
    ECHO_API_KEY_RETRIES, ECHO_API_MAX_RETRIES, ECHO_THINKING_FAST_UTILITY, get_generation_config
)
from echo_prompts import SYS_MAPS_GROUNDING


class Tools:
    class Valves(BaseModel):
        KEY_SWITCH_THRESHOLD: int = Field(
            default=ECHO_API_KEY_RETRIES,
            description="Nombre d'erreurs 429/503 avant de basculer sur la clé de secours."
        )
        MAX_RETRIES: int = Field(
            default=ECHO_API_MAX_RETRIES,
            description="Nombre de tentatives maximum."
        )
        MAPS_TIMEOUT: int = Field(
            default=120,
            description="Délai d'attente maximum (secondes) pour la recherche Maps."
        )

    def __init__(self):
        self.valves = self.Valves()

    @echo_tool
    async def search_maps(
        self,
        query: str,
        latitude: float = None,
        longitude: float = None,
        print_map: bool = True,
        __user__: dict = {},
        __metadata__: dict = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None
    ) -> Union[dict, Tuple[Any, dict]]:
        """Effectue une recherche géo-spatiale (lieux, itinéraires) via Google Maps Grounding, et affiche une carte."""
        user_id = __user__.get("id", "system")
        chat_id = (__metadata__ or {}).get("chat_id")
        lang = echo_i18n.resolve_backend_lang(
            user_id=None if user_id == "system" else user_id,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        events = EchoEvents(__event_emitter__, __event_call__)
        await events.status(
            echo_i18n.t("echo.tool.maps.exploring", lang, query=query)
        )

        payload = {
            "contents": [{"role": "user", "parts": [{"text": query}]}],
            # Grounding natif Google Maps — active l'outil googleMaps du modèle Gemini
            "tools": [{"googleMaps": {"enableWidget": True}}],
            "generationConfig": get_generation_config("MODEL_ZEPHYR", override_thinking=ECHO_THINKING_FAST_UTILITY),
            "systemInstruction": {"parts": [{"text": SYS_MAPS_GROUNDING}]}
        }

        # Contextualisation géographique si les coordonnées sont fournies
        if latitude is not None and longitude is not None:
            payload["toolConfig"] = {
                "retrievalConfig": {
                    "latLng": {
                        "latitude": float(latitude),
                        "longitude": float(longitude)
                    }
                }
            }

        try:
            # call_cascade gère : clamping politique Pipe, thinkingConfig auto.
            # MODEL_ZEPHYR est le plancher de la cascade (PROMETHEUS→APOLLO→ZEPHYR) : aucun fallback
            # descendant possible depuis ce niveau. Si ZEPHYR est indisponible, la cascade
            # est épuisée immédiatement. Utiliser MODEL_APOLLO si un repli vers ZEPHYR est souhaité.
            data, model_used, _ = await EchoGeminiClient.call_cascade(
                target_model_key="MODEL_ZEPHYR",
                payload=payload,
                user_id=user_id,
                metadata=__metadata__,
                events=events,
                threshold=self.valves.KEY_SWITCH_THRESHOLD,
                max_retries=self.valves.MAX_RETRIES,
                timeout=self.valves.MAPS_TIMEOUT,
                chat_id=chat_id,
                override_thinking=ECHO_THINKING_FAST_UTILITY,
            )

            if data is None:
                # Cascade épuisée — tous les modèles en erreur
                return wrap_tool_output(
                    text="❌ Google Maps : aucun modèle disponible (cascade épuisée). "
                         "Le Modèle DOIT vérifier les quotas API.",
                    status={"status": "error", "error_code": "cascade_exhausted"},
                )

            candidates = data.get("candidates", [])
            if not candidates:
                return wrap_tool_output(
                    text=(
                        "⚠️ Google Maps n'a renvoyé aucun résultat. "
                        "Le Modèle DOIT demander à l'utilisateur de préciser sa recherche."
                    ),
                    status={"status": "warning", "reason": "no_results"},
                )

            # Extraction du texte enrichi retourné par le grounding Gemini
            cand = candidates[0]
            full_text = ""
            if "content" in cand:
                for p in cand["content"].get("parts", []):
                    if "text" in p:
                        full_text += p["text"]

            if not full_text:
                return wrap_tool_output(
                    text="⚠️ Recherche Maps complétée mais aucune information textuelle "
                         "n'a été fournie par l'API.",
                    status={"status": "error", "error_code": "empty_response"},
                )

            await events.status(
                echo_i18n.t("echo.tool.maps.ready", lang), done=True
            )

            # Rendu UI : embed Google Maps + contexte textuel pour le LLM
            suppress_ui = (__metadata__ or {}).get("_echo_suppress_map_ui", False)
            if print_map and not suppress_ui:
                response = EchoUI.map_viewer(
                    query=query,
                    title=echo_i18n.t(
                        "echo.tool.maps.viewer_title", lang, query=query
                    ),
                    lang=lang,
                )
                return (
                    response,
                    wrap_tool_output(
                        text=full_text,
                        status={"status": "success", "query": query},
                        model_requested="MODEL_ZEPHYR",
                        model_used=model_used,
                    ),
                )

            return wrap_tool_output(
                text=full_text,
                status={"status": "success", "query": query},
                model_requested="MODEL_ZEPHYR",
                model_used=model_used,
            )

        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur Maps: {str(e)}",
                status={"status": "error", "error_code": "maps_exception"},
            )
