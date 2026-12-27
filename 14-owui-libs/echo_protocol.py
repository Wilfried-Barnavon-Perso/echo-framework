# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Protocol Adapter
author: Wilfried BARNAVON
version: 6.69.7.1
description: Couche de traduction parametres ECHO -> format API Gemini. Deux backends : AI Studio (cle API) et Code Assist v1internal (OAuth2). Fonctions pures -- aucun appel reseau, aucun etat. Point de modification unique pour adapter les requetes CA.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.7.1: Purge CA_EXCLUDED_GEN_CONF_FIELDS, normalize_generation_config, get_ca_model_id et build_ca_generation_config.
# 6.65.3.1: Simplification KISS de ChannelSentinelOutput (reason optionnel) et ChannelPartnerWhisperOutput (rationale/proposed_public_message optionnels).
# 6.64.0.2: Suppression de l'import inutilisé get_generation_config.
# 6.50.4.1: Suppression du champ short_name de VisualCriticOutput (radical désormais imposé par filename_no_ext).
# 6.45.3.1: Suppression du schéma obsolète RagDistillOutput.

import copy
from typing import Any, Dict, List, Literal, Optional, Type, Union
from pydantic import BaseModel, Field

GEMINI_SUPPORTED_SCHEMA_KEYS: frozenset = frozenset({
    "type",
    "description",
    "enum",
    "nullable",
    "properties",
    "required",
    "items",
})

GEMINI_TYPE_MAPPING: Dict[str, str] = {
    "object": "OBJECT",
    "array": "ARRAY",
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
}


# ==============================================================================
# MODÈLES PYDANTIC SSOT POUR SORTIES JSON CONTRAINTES (GEMINI 3+ responseSchema)
# ==============================================================================

class SkillRouterOutput(BaseModel):
    best_matches: List[str] = Field(default_factory=list, description="Liste des compétences pertinentes sélectionnées.")


class HandoffSpec(BaseModel):
    acquis: str = Field(..., min_length=1, description="Faits établis, vérifiés et décisions déjà tranchées.")
    ressources: List[str] = Field(
        default_factory=list,
        description="Pointeurs exacts vers les productions ou sources (URNs codex:..., sandbox/<sid>/..., IDs fichiers/RAG, URLs).",
    )
    mission: str = Field(..., min_length=1, description="Mission précise attendue du destinataire et contraintes impératives.")


class VisualCriticOutput(BaseModel):
    verdict: Literal["APPROVED", "REJECTED"] = Field(description="Verdict de conformité visuelle.")
    score: int = Field(description="Score esthétique et technique de 0 à 100.")
    analysis: str = Field(description="Analyse critique détaillée.")
    defects: List[str] = Field(default_factory=list, description="Défauts visuels ou anomalies identifiés.")
    correction_prompt: str = Field(default="", description="Prompt de correction à appliquer.")


class FastTrackTitleOutput(BaseModel):
    title: str = Field(description="Titre concis généré pour la conversation.")


class FastTrackTagsOutput(BaseModel):
    tags: List[str] = Field(default_factory=list, description="Tags générés pour la conversation.")


class FastTrackFollowUpsOutput(BaseModel):
    follow_ups: List[str] = Field(default_factory=list, description="Suggestions de relances ou questions suivantes.")


FAST_TRACK_TASK_SCHEMAS: Dict[str, Type[BaseModel]] = {
    "title_generation": FastTrackTitleOutput,
    "tags_generation": FastTrackTagsOutput,
    "follow_up_generation": FastTrackFollowUpsOutput,
}


def normalize_response_schema(schema: Union[Type[BaseModel], dict, None]) -> Optional[dict]:
    """
    Normalise un modèle Pydantic ou un schéma JSON Schema brut au format Gemini OpenAPI 3.0.

    Gemini OpenAPI 3.0 exige :
    - Clés autorisées : type, description, enum, nullable, properties, required, items.
    - Types en majuscules : OBJECT, ARRAY, STRING, INTEGER, NUMBER, BOOLEAN.
    - Résolution inline des $defs / $ref (aucun $ref externe autorisé).
    - Conversion des anyOf / oneOf nullables en type unique avec nullable=True.
    - Conversion de prefixItems en items.
    """
    if schema is None:
        return None

    if isinstance(schema, type) and issubclass(schema, BaseModel):
        if hasattr(schema, "model_json_schema"):
            raw_dict = schema.model_json_schema()
        else:
            raw_dict = schema.schema()
    elif isinstance(schema, dict):
        raw_dict = schema
    else:
        return None

    root = copy.deepcopy(raw_dict)
    defs = root.pop("$defs", root.pop("definitions", {}))

    def _resolve_node(node: Any) -> Any:
        if not isinstance(node, dict):
            return node

        current = dict(node)

        # 1. Résolution de $ref
        ref = current.pop("$ref", None)
        if ref and isinstance(ref, str):
            ref_name = ref.split("/")[-1]
            if ref_name in defs:
                resolved_def = copy.deepcopy(defs[ref_name])
                for k, v in current.items():
                    resolved_def[k] = v
                current = resolved_def

        # 2. Résolution anyOf / oneOf (support Optionals/Nullables)
        branches = current.pop("anyOf", current.pop("oneOf", None))
        if isinstance(branches, list) and branches:
            is_nullable = any(isinstance(b, dict) and b.get("type") == "null" for b in branches)
            if is_nullable:
                current["nullable"] = True
            non_null = [b for b in branches if isinstance(b, dict) and b.get("type") != "null"]
            if non_null:
                primary = copy.deepcopy(non_null[0])
                for k, v in primary.items():
                    if k not in current:
                        current[k] = v

        # 3. Conversion prefixItems -> items
        prefix_items = current.pop("prefixItems", None)
        if prefix_items and "items" not in current:
            if isinstance(prefix_items, list) and prefix_items:
                current["items"] = prefix_items[0]
            elif isinstance(prefix_items, dict):
                current["items"] = prefix_items

        # 4. Mapping de types
        raw_type = current.get("type")
        if isinstance(raw_type, str):
            t_lower = raw_type.lower()
            if t_lower in GEMINI_TYPE_MAPPING:
                current["type"] = GEMINI_TYPE_MAPPING[t_lower]
            elif t_lower == "null":
                current["nullable"] = True
                current.pop("type", None)
        elif isinstance(raw_type, list):
            if "null" in raw_type:
                current["nullable"] = True
            non_null_types = [t for t in raw_type if t != "null"]
            if non_null_types:
                t_first = non_null_types[0].lower()
                if t_first in GEMINI_TYPE_MAPPING:
                    current["type"] = GEMINI_TYPE_MAPPING[t_first]

        # 5. Normalisation récursive des sous-arbres (properties et items)
        if "properties" in current and isinstance(current["properties"], dict):
            current["properties"] = {k: _resolve_node(v) for k, v in current["properties"].items()}

        if "items" in current:
            current["items"] = _resolve_node(current["items"])

        # 6. Filtrage strict Gemini OpenAPI 3.0
        cleaned = {k: v for k, v in current.items() if k in GEMINI_SUPPORTED_SCHEMA_KEYS}
        return cleaned

    return _resolve_node(root)


class ChannelSentinelOutput(BaseModel):
    """Sortie structurée binaire de la sentinelle Écho #0 en canal."""
    speak: bool = Field(..., description="True uniquement si Écho #0 doit intervenir publiquement.")
    reason: str = Field(default="", description="Justification optionnelle de la décision.")


class ChannelPartnerWhisperOutput(BaseModel):
    """Sortie structurée d'évaluation privée pour une Partenaire Écho #k."""
    should_whisper: bool = Field(..., description="True uniquement si une opportunité à forte valeur ajoutée justifie une proposition privée.")
    rationale: str = Field(default="", description="Explication privée concise (1-2 phrases) destinée au propriétaire de la Partenaire.")
    proposed_public_message: str = Field(default="", description="Ébauche optionnelle (remplacée en production par le tour outillé Étape 2).")
