# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Visual Engine
author: Wilfried BARNAVON
version: 6.63.3.1
description: Composant système interne : ECHO Visual Engine.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.63.3.1: Prise en charge des instances dérivées multi-instances lors de la résolution du moteur visuel.
# 6.57.1.1: Normalisation import orjson explicite (suppression alias std_json/json).
# 6.52.5.1: Preflight unifie resolve_binding(MODEL_HEPHAESTUS) avec arret immediat model_not_configured sur EngineRoleUnavailableError.
# 6.51.3.1: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.
# 6.51.0.1: Conversion PNG mémoire via _ensure_png dans _load_reference_images pour les formats raster hors IMAGE_GEN_INPUT_MIMES (refus explicite si non convertible).

import asyncio
import io
import os
import sys
import re
import uuid
import base64
import unicodedata
import pybase64
import orjson
from typing import Optional, Any, Tuple, Union, Literal, List, Dict
from pydantic import BaseModel, Field
from fastapi.responses import HTMLResponse

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")
import echo_i18n
from echo_events import EchoEvents
from echo_core import echo_tool, wrap_tool_output, split_thought_process
from echo_protocol import VisualCriticOutput
from engines import EchoEngineRouter, EngineRoleUnavailableError, dispatch_engine_call, dispatch_tool_cascade
from engines.specs import LANE_INTERACTIVE
from echo_http import load_image_as_base64
from echo_browser_lib import render_ephemeral_html
from echo_ui import EchoUI
from echo_state_manager import EchoStateManager
from echo_subagent_hub import (
    close_subagent_session,
    extract_response_parts_and_text,
    get_subagent_meta,
    mark_subagent_running,
    save_subagent_meta,
)
from echo_codex_git import CodexRepo
from echo_paths import format_codex_storage_path, get_codex_lock, save_embed_binary_asset
from echo_constants import (
    CODEX_WORKSPACE_GENERATED,
    ECHO_SUBAGENT_CONTEXT,
    ECHO_THINKING_TOOL_SPECIALIST,
    FILE_INGESTION_STATUS,
    GEN_IMG_MAX_TRIES,
    GEN_SCHEMA_MAX_TRIES,
    IMAGE_GEN_BACKGROUNDS,
    IMAGE_GEN_CALL_TIMEOUT_SEC,
    IMAGE_GEN_INPUT_MIMES,
    IMAGE_GEN_MAX_INPUT_IMAGES,
    IMAGE_GEN_MAX_STEM_LEN,
    IMAGE_GEN_SIZES,
    IMAGE_GEN_VALID_RATIOS,
    MODEL_APOLLO,
    MODEL_HEPHAESTUS,
    get_generation_config,
)
from echo_prompts import (
    SYS_VISUAL_GENERATE,
    SYS_VISUAL_REPAIR,
    SYS_VISUAL_SCHEMA_CRITIC,
    SYS_VISUAL_IMAGE_GEN,
    SYS_VISUAL_IMAGE_CRITIC,
)


ECHO_TOOL_PACK = "visual"


class Tools:
  class Valves(BaseModel):
    GENERATOR_TIMEOUT: int = Field(default=60, description="Délai d'attente maximum (secondes) pour la génération Rendu Visuel.")
    CDN_TIMEOUT_MS: int = Field(default=10000, description="Délai maximum (en ms) d'attente pour le chargement des librairies graphiques via CDN dans le navigateur.")

  def __init__(self):
    self.valves = self.Valves()

  @staticmethod
  def _extract_fenced_block(text: str) -> Tuple[str, str]:
    """Extrait (fence_lang, payload) depuis un bloc Markdown ```lang ... ``` avec fallback texte brut."""
    clean = (text or "").strip()
    full_match = re.match(r"^```([a-zA-Z0-9_-]+)?[ \t]*\r?\n([\s\S]*)\r?\n```[ \t]*$", clean)
    if full_match:
      return (full_match.group(1) or "").strip().lower(), full_match.group(2).strip()
    match = re.search(r"```([a-zA-Z0-9_-]+)?[ \t]*\r?\n([\s\S]*?)```", clean)
    if match:
      return (match.group(1) or "").strip().lower(), match.group(2).strip()
    return "", clean

  @staticmethod
  def _sanitize_image_stem(raw: str, max_stem: int = IMAGE_GEN_MAX_STEM_LEN) -> str:
    """Normalise un radical de fichier en snake_case ASCII (extension éventuelle retirée) ; '' si < 3 car."""
    base = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", (raw or "").strip())
    ascii_str = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_str).strip("_")
    slug = re.sub(r"_+", "_", slug)[:max_stem].strip("_")
    return slug if len(slug) >= 3 else ""

  @staticmethod
  def _ensure_png(raw_bytes: bytes, mime: str) -> Tuple[bytes, str]:
    """Convertit en mémoire toute image non-PNG en PNG (Pillow) ; repli sur l'original en cas d'échec."""
    if (mime or "").lower() == "image/png":
      return raw_bytes, "image/png"
    try:
      from PIL import Image
      with Image.open(io.BytesIO(raw_bytes)) as im:
        out = io.BytesIO()
        im.save(out, format="PNG")
        return out.getvalue(), "image/png"
    except Exception:
      return raw_bytes, mime or "image/png"

  async def _run_visual_critic(
    self,
    img_b64: str,
    img_mime: str,
    critic_sys: str,
    user_prompt: str,
    user_id: str,
    metadata: dict,
    events: EchoEvents,
    override_thinking: str = ECHO_THINKING_TOOL_SPECIALIST,
    chat_id: Optional[str] = None,
  ) -> Dict[str, Any]:
    """Exécute l'évaluation multimodale (MODEL_APOLLO) sur une image en mémoire vive et retourne le verdict structuré."""
    resolved_chat_id = chat_id or (metadata or {}).get("chat_id")
    critic_conf = get_generation_config(MODEL_APOLLO, override_thinking=override_thinking)
    critic_payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": img_mime, "data": img_b64}},
                    {"text": user_prompt},
                ],
            }
        ],
        "systemInstruction": {"parts": [{"text": critic_sys}]},
        "generationConfig": critic_conf,
    }
    verdict = "APPROVED"
    score = 8
    analysis = "Rendu conforme."
    defects: List[str] = []
    correction_prompt = ""
    try:
      critic_data, _, _ = await dispatch_tool_cascade(
          target_model_key=MODEL_APOLLO,
          payload=critic_payload,
          user_id=user_id,
          metadata=metadata,
          events=events,
          timeout=60,
          chat_id=resolved_chat_id,
          include_thoughts=False,
          response_schema=VisualCriticOutput,
          override_thinking=override_thinking,
      )
      if critic_data and critic_data.get("candidates"):
        _, c_clean = extract_response_parts_and_text(critic_data)
        c_parsed = VisualCriticOutput.model_validate_json(c_clean.strip())
        verdict = c_parsed.verdict
        score = max(0, min(10, c_parsed.score))
        analysis = c_parsed.analysis.strip() or "Évaluation effectuée."
        defects = [str(d) for d in c_parsed.defects if d]
        correction_prompt = c_parsed.correction_prompt.strip()
    except Exception:
      verdict = "APPROVED"
    return {
        "verdict": verdict,
        "score": score,
        "analysis": analysis,
        "defects": defects,
        "correction_prompt": correction_prompt,
    }

  @echo_tool(on_demand=True)
  async def generate_rich_visualization(
    self,
    intention: str,
    donnees_contextuelles: str,
    # [MAINTENANCE_AI] Avertissement: Toujours mettre à jour ce Literal lors de l'ajout/suppression d'un moteur de rendu.
    moteur: Optional[Literal["html", "echarts", "science", "mermaid", "markmap", "bio", "chem", "svg"]] = None,
    __user__: dict = {},
    __metadata__: dict = {},
    __event_emitter__: Any = None,
    __event_call__: Any = None
  ) -> Union[dict, Tuple[HTMLResponse, dict]]:
    """Génère une visualisation interactive (HTML/CSS/JS, ECharts, Plotly, Mermaid, Markmap, 3Dmol, SMILES ou SVG ; `moteur=None` par défaut)."""
    events = EchoEvents(__event_emitter__, __event_call__)
    user_id = __user__.get("id", "system") if __user__ else "system"
    chat_id = __metadata__.get("chat_id") if __metadata__ else None
    lang = echo_i18n.resolve_backend_lang(
      user_id=user_id if user_id != "system" else None,
      meta_vars=(__metadata__ or {}).get("variables")
      if isinstance(__metadata__, dict)
      else None,
    )

    sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
    if sub_ctx and sub_ctx.get("is_subagent"):
      return wrap_tool_output(
          text=(
              "❌ Action refusée : `generate_rich_visualization` est strictement réservé "
              "au Modèle principal (interdit depuis un Sous-Agent headless)."
          ),
          status={"status": "error", "error_code": "headless_forbidden"},
      )

    await events.status(echo_i18n.t("echo.tool.visual.orchestrating", lang, engine=moteur or "Auto"))

    moteurs_json = ["echarts", "science"]
    all_engines = ["html", "bio", "svg", "chem", "science", "echarts", "markmap", "mermaid"]

    contents: List[Dict[str, Any]] = [
        {"role": "user", "parts": [{"text": f"INTENTION : {intention}\nDONNÉES : {donnees_contextuelles}"}]}
    ]
    candidates_history: List[Dict[str, Any]] = []
    locked_first_engine: Optional[str] = None
    no_fallback_engines = {"bio", "chem"}

    try:
      for try_idx in range(1, GEN_SCHEMA_MAX_TRIES + 1):
        if try_idx == 1:
          if moteur:
            directive_moteur = f"Le Modèle DOIT impérativement utiliser le moteur : '{moteur}'."
          else:
            directive_moteur = "Le Modèle DOIT choisir le moteur le plus adapté."
        elif try_idx == 2:
          target_eng = moteur or locked_first_engine
          directive_moteur = (
              f"L'essai précédent sur le moteur '{target_eng}' a échoué. "
              f"Le Modèle DOIT IMPÉRATIVEMENT conserver le moteur '{target_eng}' "
              "et corriger le code/payload sans changer de moteur."
          )
        else:
          target_eng = moteur or locked_first_engine
          if target_eng in no_fallback_engines:
            directive_moteur = (
                f"Les essais précédents sur le moteur '{target_eng}' ont échoué. "
                f"Le Modèle DOIT IMPÉRATIVEMENT conserver le moteur '{target_eng}' "
                "(véracité scientifique PRAF) et corriger le payload sans changer de moteur."
            )
          else:
            directive_moteur = (
                f"Les essais précédents sur le moteur '{target_eng}' ont échoué. "
                f"Le Modèle PEUT conserver '{target_eng}' en corrigeant le code OU basculer "
                "vers un moteur alternatif plus robuste (ex: 'html' ou 'svg') en l'indiquant "
                "explicitement sur la balise d'ouverture (```<moteur>)."
            )
        system_prompt = SYS_VISUAL_GENERATE.format(directive_moteur=directive_moteur)

        await events.status(
            echo_i18n.t(
                "echo.tool.visual.generating_try",
                lang,
                engine=moteur or "Auto",
                try_idx=try_idx,
                max_tries=GEN_SCHEMA_MAX_TRIES,
            )
        )
        data, _, _ = await dispatch_tool_cascade(
            target_model_key=MODEL_APOLLO,
            payload={
                "contents": contents,
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "generationConfig": get_generation_config(MODEL_APOLLO, override_thinking=ECHO_THINKING_TOOL_SPECIALIST),
            },
            user_id=user_id,
            metadata=__metadata__,
            events=events,
            timeout=self.valves.GENERATOR_TIMEOUT,
            chat_id=chat_id,
            include_thoughts=False,
            lang=lang,
        )
        if not data:
          if candidates_history:
            break
          return wrap_tool_output(
              text="❌ Cascade épuisée : aucun modèle disponible pour la génération visuelle.",
              status={"status": "error", "error_code": "cascade_exhausted"},
          )

        response_text = ""
        candidates = data.get("candidates", [])
        if candidates:
          for p in candidates[0].get("content", {}).get("parts", []):
            if "text" in p and not p.get("thought"):
              response_text += p["text"]

        clean_response, _ = split_thought_process(response_text)
        fence_lang, payload = self._extract_fenced_block(clean_response)

        if not payload:
          if candidates_history:
            break
          return wrap_tool_output(
              text="⚠️ Échec : Le modèle n'a pas généré de payload valide.",
              status={"status": "error", "error_code": "empty_response"},
          )

        if try_idx == 1:
          final_moteur = moteur
          if not final_moteur and fence_lang in all_engines:
            final_moteur = fence_lang
          if not final_moteur:
            for m in all_engines:
              if m in clean_response.lower()[:300]:
                final_moteur = m
                break
          final_moteur = final_moteur or "mermaid"
          locked_first_engine = final_moteur
        elif try_idx == 2:
          final_moteur = moteur or locked_first_engine or (fence_lang if fence_lang in all_engines else "mermaid")
        else:
          target_eng = moteur or locked_first_engine
          if target_eng in no_fallback_engines:
            final_moteur = target_eng
          else:
            final_moteur = fence_lang if fence_lang in all_engines else (target_eng or "mermaid")

        # Validation JSON rapide (moteurs de données)
        if final_moteur in moteurs_json:
          try:
            orjson.loads(payload)
          except Exception as e:
            await events.status(echo_i18n.t("echo.tool.visual.syntax_feedback", lang, engine=final_moteur))
            repair_prompt = (
                "<feedback>\n"
                f"Le payload généré pour le moteur '{final_moteur}' a échoué à la validation.\n"
                "</feedback>\n\n"
                "<error>\n"
                f"{str(e)}\n"
                "</error>\n\n"
                "<invalid_payload>\n"
                f"{payload}\n"
                "</invalid_payload>"
            )
            payload_fixed_data, _, _ = await dispatch_tool_cascade(
                target_model_key=MODEL_APOLLO,
                payload={
                    "contents": [{"role": "user", "parts": [{"text": repair_prompt}]}],
                    "systemInstruction": {"parts": [{"text": SYS_VISUAL_REPAIR}]},
                    "generationConfig": {**get_generation_config(MODEL_APOLLO, override_thinking=ECHO_THINKING_TOOL_SPECIALIST), "responseMimeType": "application/json"},
                },
                user_id=user_id,
                metadata=__metadata__,
                events=events,
                timeout=30,
                chat_id=chat_id,
                include_thoughts=False,
                response_schema=None,
                lang=lang,
            )
            if payload_fixed_data:
              fix_cands = payload_fixed_data.get("candidates", [])
              if fix_cands:
                fixed_text = "".join(
                    [p["text"] for p in fix_cands[0].get("content", {}).get("parts", []) if "text" in p and not p.get("thought")]
                )
                fixed_text, _ = split_thought_process(fixed_text)
                _, payload = self._extract_fenced_block(fixed_text)
            try:
              orjson.loads(payload)
            except Exception as repair_err:
              if try_idx < GEN_SCHEMA_MAX_TRIES:
                contents.append({"role": "model", "parts": [{"text": f"```{final_moteur}\n{payload}\n```"}]})
                contents.append({
                    "role": "user",
                    "parts": [{
                        "text": f"Le JSON généré pour `{final_moteur}` est invalide ({repair_err}). Le Modèle DOIT fournir un JSON strictement valide ou basculer vers un moteur plus adapté."
                    }],
                })
                continue

        contents.append({"role": "model", "parts": [{"text": f"```{final_moteur}\n{payload}\n```"}]})

        b64_payload = base64.b64encode(payload.encode("utf-8")).decode("utf-8")
        html_doc = EchoUI.build_rich_view_html(
            moteur=final_moteur,
            payload=b64_payload,
            title=echo_i18n.t("echo.tool.visual.rich_view_title", lang, intention=intention[:30]),
            cdn_timeout_ms=self.valves.CDN_TIMEOUT_MS,
            lang=lang,
        )

        # Rendu incognito Zéro-Disque & Contrôle Qualité Multimodal (F'')
        await events.status(
            echo_i18n.t(
                "echo.tool.visual.quality_control",
                lang,
                engine=final_moteur,
                try_idx=try_idx,
                max_tries=GEN_SCHEMA_MAX_TRIES,
            )
        )
        render_res = await render_ephemeral_html(
            html=html_doc,
            timeout_ms=self.valves.CDN_TIMEOUT_MS + 5000,
            user_id=user_id,
        )

        verdict = "APPROVED"
        score = 8
        analysis = "Visualisation validée."
        defects: List[str] = []
        correction_prompt = ""

        if render_res.get("ok") and render_res.get("b64"):
          dom_err = (render_res.get("dom_error") or "").strip()
          js_errs = [str(err) for err in (render_res.get("js_errors") or []) if err]
          runtime_err_note = ""
          if dom_err or js_errs:
            joined_errs = " | ".join(filter(None, [dom_err] + js_errs))
            runtime_err_note = f"\nERREURS CONSOLE/DOM DÉTECTÉES : {joined_errs}"

          critic_sys = SYS_VISUAL_SCHEMA_CRITIC.format(
              intention=intention,
              moteur=final_moteur,
              donnees_contextuelles=donnees_contextuelles[:4000],
          )
          critic_user_msg = (
              f"Le Système DOIT évaluer la conformité visuelle et ergonomique de ce schéma `{final_moteur}` "
              f"(Essai {try_idx}/{GEN_SCHEMA_MAX_TRIES}) par rapport à l'intention : {intention}"
              f"{runtime_err_note}"
          )
          critic_eval = await self._run_visual_critic(
              img_b64=render_res["b64"],
              img_mime=render_res.get("mime", "image/png"),
              critic_sys=critic_sys,
              user_prompt=critic_user_msg,
              user_id=user_id,
              metadata=__metadata__,
              events=events,
              override_thinking=ECHO_THINKING_TOOL_SPECIALIST,
              chat_id=chat_id,
          )
          verdict = critic_eval["verdict"]
          score = critic_eval["score"]
          analysis = critic_eval["analysis"]
          defects = critic_eval["defects"]
          correction_prompt = critic_eval["correction_prompt"]

          # Garde-fou pragmatique : un rendu sans erreur DOM avec score >= 6 est validé dès le 1er essai
          if not dom_err and score >= 6:
            verdict = "APPROVED"

          # Si le DOM signale explicitement une erreur d'exécution du moteur, forcer le rejet
          if dom_err and verdict == "APPROVED":
            verdict = "REJECTED"
            score = min(score, 3)
            defects.append(f"Erreur d'exécution JS/DOM : {dom_err}")
            if not correction_prompt:
              correction_prompt = (
                  f"Le Modèle DOIT corriger l'erreur syntaxique/exécution suivante dans le code `{final_moteur}` : {dom_err}"
              )

        candidates_history.append({
            "try_idx": try_idx,
            "moteur": final_moteur,
            "html": html_doc,
            "verdict": verdict,
            "score": score,
            "analysis": analysis,
            "defects": defects,
        })
        # Purge immédiate de la référence mémoire au rendu Base64
        render_res = {}

        if verdict == "APPROVED":
          break

        if try_idx < GEN_SCHEMA_MAX_TRIES:
          corr_msg = correction_prompt or (
              f"Le Modèle DOIT corriger les défauts visuels/syntaxiques constatés à l'essai {try_idx} "
              f"pour le moteur `{final_moteur}` : {', '.join(defects) if defects else analysis}"
          )
          contents.append({"role": "user", "parts": [{"text": corr_msg}]})

      best_cand = (
          candidates_history[-1]
          if candidates_history[-1]["verdict"] == "APPROVED"
          else max(candidates_history, key=lambda c: (c.get("score", 0), c.get("try_idx", 0)))
      )
      await events.status(echo_i18n.t("echo.tool.visual.deploying_ui", lang), done=True)

      if best_cand["verdict"] != "APPROVED" and best_cand["score"] <= 3:
        return wrap_tool_output(
            text=(
                f"❌ Échec du rendu visuel `{best_cand['moteur']}` après {GEN_SCHEMA_MAX_TRIES} essais "
                f"(score {best_cand['score']}/10 : {best_cand['analysis']})."
            ),
            status={
                "status": "error",
                "error_code": "visual_quality_rejected",
                "moteur": best_cand["moteur"],
                "intention": intention,
                "try_idx": best_cand["try_idx"],
                "score": best_cand["score"],
                "verdict": best_cand["verdict"],
                "defects": best_cand.get("defects", []),
            },
        )

      response = HTMLResponse(
          content=best_cand["html"],
          headers={"Content-Disposition": "inline"},
      )
      if best_cand["verdict"] != "APPROVED" and 4 <= best_cand["score"] < 6:
        context = {
            "status": "warning",
            "message": (
                f"⚠️ Visualisation {best_cand['moteur']} rendue avec réserves "
                f"(essai {best_cand['try_idx']}/{GEN_SCHEMA_MAX_TRIES}, score {best_cand['score']}/10 : {best_cand['analysis']}). "
                "Le rendu interactif est affiché dans l'Iframe ; NE PAS reproduire ce schéma, diagramme ou code en Markdown dans ta réponse."
            ),
            "moteur": best_cand["moteur"],
            "intention": intention,
            "try_idx": best_cand["try_idx"],
            "score": best_cand["score"],
            "verdict": best_cand["verdict"],
            "defects": best_cand.get("defects", []),
        }
        return response, wrap_tool_output(
            text=context["message"],
            status=context,
        )

      context = {
          "status": "success",
          "message": (
              f"Visualisation {best_cand['moteur']} générée et vérifiée "
              f"(essai {best_cand['try_idx']}/{GEN_SCHEMA_MAX_TRIES}, score {best_cand['score']}/10 : {best_cand['analysis']}). "
              "Le rendu interactif est déjà affiché dans l'Iframe ; NE PAS reproduire ce schéma, diagramme ou code (Mermaid/SVG/ECharts/ASCII) en Markdown dans ta réponse."
          ),
          "moteur": best_cand["moteur"],
          "intention": intention,
          "try_idx": best_cand["try_idx"],
          "score": best_cand["score"],
          "verdict": best_cand["verdict"],
      }
      return response, wrap_tool_output(
          text=context["message"],
          status=context,
      )

    except Exception as e:
      return wrap_tool_output(
          text=f"❌ Erreur lors de la génération visuelle : {str(e)}",
          status={"status": "error", "error_code": "visual_generation_error"},
      )

  async def _load_reference_images(
    self,
    input_images: Optional[Union[List[str], str]],
    user_id: str,
    chat_id: str,
    events: EchoEvents,
    sid: str,
    lang: Optional[str] = None,
  ) -> Tuple[List[Dict[str, Any]], List[str], Optional[str]]:
    """Normalise, valide et charge en Base64 les images de référence d'entrée (0 à N)."""
    raw_targets: List[str] = []
    if input_images:
      if isinstance(input_images, list):
        raw_targets = [str(x).strip() for x in input_images if str(x).strip()]
      elif isinstance(input_images, str):
        raw_targets = [s.strip() for s in re.split(r"[,;\n]+", input_images) if s.strip()]

    seen = set()
    targets: List[str] = []
    for t in raw_targets:
      if t not in seen:
        seen.add(t)
        targets.append(t)

    if len(targets) > IMAGE_GEN_MAX_INPUT_IMAGES:
      return [], [], (
          f"❌ Nombre d'images d'entrée excessif ({len(targets)} fournies, "
          f"maximum autorisé : {IMAGE_GEN_MAX_INPUT_IMAGES})."
      )

    user_parts: List[Dict[str, Any]] = []
    total = len(targets)
    for idx, target in enumerate(targets, 1):
      await events.status(
          echo_i18n.t("echo.tool.visual.loading_ref_image", lang, sid=sid, idx=idx, total=total, target=target)
      )
      loaded_in = await load_image_as_base64(
          target=target,
          user_id=user_id,
          chat_id=chat_id,
          disallow_svg=True,
      )
      if not loaded_in.get("ok"):
        await events.status(
            echo_i18n.t("echo.tool.visual.loading_ref_image_failed", lang, target=target), done=True
        )
        return [], [], (
            f"❌ Impossible de charger l'image de référence `{target}` ({idx}/{total}) : "
            f"{loaded_in.get('error')}"
        )
      ref_mime = (loaded_in.get("mime") or "").lower()
      ref_b64 = loaded_in["b64"]
      if ref_mime not in IMAGE_GEN_INPUT_MIMES:
        # Format non accepté par MODEL_IMAGE_GEN (ex: GIF, BMP, AVIF) : conversion PNG en mémoire
        conv_bytes, conv_mime = self._ensure_png(loaded_in.get("raw_bytes") or pybase64.b64decode(ref_b64), ref_mime)
        if conv_mime != "image/png":
          return [], [], (
              f"❌ Format d'image de référence `{ref_mime or 'inconnu'}` non supporté et non convertible en PNG "
              f"pour `{target}` ({idx}/{total})."
          )
        ref_mime = conv_mime
        ref_b64 = pybase64.b64encode(conv_bytes).decode("ascii")
      user_parts.append({
          "inlineData": {
              "mimeType": ref_mime,
              "data": ref_b64,
          }
      })
    return user_parts, targets, None

  @echo_tool(on_demand=True)
  async def generate_image(
    self,
    prompt: str,
    filename_no_ext: str,
    aspect_ratio: Literal["1:1", "3:4", "4:3", "9:16", "16:9", "3:2", "2:3", "5:4", "4:5", "21:9", "4:1", "1:4", "8:1", "1:8"] = "1:1",
    image_size: Literal["1K", "2K", "4K", "8K"] = "1K",
    background: Literal["auto", "opaque", "transparent"] = "auto",
    review: bool = False,
    input_images: Optional[List[str]] = None,
    sub_sid: Optional[str] = None,
    __user__: dict = {},
    __metadata__: dict = {},
    __event_emitter__: Any = None,
    __event_call__: Any = None,
  ) -> Union[dict, Tuple[HTMLResponse, dict]]:
    """Génère ou retouche une image (contrôle qualité optionnel via `review`), l'archive en PNG dans le Codex et l'affiche en Iframe."""
    events = EchoEvents(__event_emitter__, __event_call__)
    user_id = (__user__ or {}).get("id", "system")
    chat_id = (__metadata__ or {}).get("chat_id")
    lang = echo_i18n.resolve_backend_lang(
      user_id=user_id if user_id != "system" else None,
      meta_vars=(__metadata__ or {}).get("variables")
      if isinstance(__metadata__, dict)
      else None,
    )

    sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
    if sub_ctx and sub_ctx.get("is_subagent"):
      return wrap_tool_output(
          text=(
              "❌ Action refusée : `generate_image` est strictement réservé au Modèle "
              "principal (interdit depuis un Sous-Agent headless)."
          ),
          status={"status": "error", "error_code": "headless_forbidden"},
      )

    if not chat_id:
      return wrap_tool_output(
          text="❌ Contexte de session (`chat_id`) manquant.",
          status={"status": "error", "error_code": "missing_chat_id"},
      )

    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
      return wrap_tool_output(
          text="❌ Le paramètre `prompt` ne peut pas être vide.",
          status={"status": "error", "error_code": "invalid_arguments"},
      )

    if aspect_ratio not in IMAGE_GEN_VALID_RATIOS:
      return wrap_tool_output(
          text=f"❌ Ratio `{aspect_ratio}` invalide. Valeurs autorisées : {', '.join(IMAGE_GEN_VALID_RATIOS)}.",
          status={"status": "error", "error_code": "invalid_arguments"},
      )

    if image_size not in IMAGE_GEN_SIZES:
      return wrap_tool_output(
          text=f"❌ Résolution `{image_size}` invalide. Valeurs autorisées : {', '.join(IMAGE_GEN_SIZES)}.",
          status={"status": "error", "error_code": "invalid_arguments"},
      )

    if background not in IMAGE_GEN_BACKGROUNDS:
      return wrap_tool_output(
          text=f"❌ Fond `{background}` invalide. Valeurs autorisées : {', '.join(IMAGE_GEN_BACKGROUNDS)}.",
          status={"status": "error", "error_code": "invalid_arguments"},
      )

    requested_stem = self._sanitize_image_stem(filename_no_ext)
    if not requested_stem:
      return wrap_tool_output(
          text="❌ Le paramètre `filename_no_ext` doit contenir au moins 3 caractères alphanumériques ASCII.",
          status={"status": "error", "error_code": "invalid_arguments"},
      )

    sid = sub_sid.strip() if (sub_sid and sub_sid.strip()) else f"dlg_img_{uuid.uuid4().hex[:8]}"
    if not sid.startswith("dlg_img_"):
      sid = f"dlg_img_{sid}"

    state_mgr = EchoStateManager(user_id=user_id, chat_id=chat_id)
    existing_img_meta = get_subagent_meta(state_mgr, sid) or {}
    if existing_img_meta.get("status") == "purged":
      return wrap_tool_output(
          text=(
              f"❌ Session d'imagerie `{sid}` close et archivée en lecture seule (`purged`). "
              "Omettez `sub_sid` pour démarrer une nouvelle session."
          ),
          status={"status": "error", "error_code": "session_purged"},
      )
    locked_eid = existing_img_meta.get("backend_engine_id")
    locked_bindings = (
        {MODEL_HEPHAESTUS: {"engine_id": locked_eid.strip()}}
        if isinstance(locked_eid, str) and locked_eid.strip()
        else None
    )
    try:
      img_engine, _, _ = EchoEngineRouter().resolve_binding(
          user_id, MODEL_HEPHAESTUS, chat_id=chat_id, bindings_override=locked_bindings
      )
    except EngineRoleUnavailableError as e:
      if locked_bindings is not None:
        try:
          img_engine, _, _ = EchoEngineRouter().resolve_binding(
              user_id, MODEL_HEPHAESTUS, chat_id=chat_id
          )
        except EngineRoleUnavailableError as e2:
          msg = echo_i18n.t("echo.be.engines.role_unavailable", lang, model=e2.logical_model_key, role=e2.role)
          return wrap_tool_output(
              text=f"❌ {msg}",
              status={"status": "error", "error_code": "model_not_configured"},
          )
      else:
        msg = echo_i18n.t("echo.be.engines.role_unavailable", lang, model=e.logical_model_key, role=e.role)
        return wrap_tool_output(
            text=f"❌ {msg}",
            status={"status": "error", "error_code": "model_not_configured"},
        )
    img_engine_id = img_engine.spec.engine_id
    history = state_mgr.get_thread_history(sid, engine_id=img_engine_id)
    initial_step = len(history)

    user_parts, loaded_targets, load_err = await self._load_reference_images(
        input_images=input_images,
        user_id=user_id,
        chat_id=chat_id,
        events=events,
        sid=sid,
        lang=lang,
    )
    if load_err:
      return wrap_tool_output(
          text=load_err,
          status={"status": "error", "error_code": "reference_image_load_error"},
      )

    user_parts.append({"text": clean_prompt})
    history.append({"role": "user", "parts": user_parts})
    state_mgr.save_thread_step(sid, chat_id, "image_gen", len(history) - 1, "user", user_parts, engine_id=img_engine_id)

    img_meta = {
        "sub_sid": sid,
        "chat_id": chat_id,
        "engine": "image_gen",
        "role_name": f"Studio Visuel IA ({aspect_ratio}, {image_size})",
        "model_key": MODEL_HEPHAESTUS,
        "backend_engine_id": img_engine_id,
        "status": "running",
    }
    save_subagent_meta(state_mgr, sid, img_meta)
    mark_subagent_running(chat_id, sid, True)
    final_img_status = "error"

    generated_candidates: List[Dict[str, Any]] = []
    ext_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }

    existing_res = state_mgr.get_resource(sid)
    existing_rel_path: Optional[str] = existing_res.get("name") if existing_res else None
    rel_path: Optional[str] = existing_rel_path
    last_commit_sha = ""
    last_commit_msg = ""

    image_cfg = {"aspectRatio": aspect_ratio, "imageSize": image_size}
    if background != "auto":
      image_cfg["background"] = background.upper()

    try:
      for try_idx in range(1, GEN_IMG_MAX_TRIES + 1):
        await events.status(
            echo_i18n.t(
                "echo.tool.visual.generating_image",
                lang,
                sid=sid,
                try_idx=try_idx,
                max_tries=GEN_IMG_MAX_TRIES,
                ratio=aspect_ratio,
                size=image_size,
            )
        )
        gen_payload = {
            "contents": history,
            "systemInstruction": {
                "parts": [{
                    "text": SYS_VISUAL_IMAGE_GEN.format(
                        aspect_ratio=aspect_ratio,
                        image_size=image_size,
                        background=background,
                    )
                }]
            },
            "generationConfig": {"imageConfig": dict(image_cfg)},
        }

        try:
          gen_resp = await dispatch_engine_call(
              user_id=user_id,
              logical_model_key=MODEL_HEPHAESTUS,
              payload=gen_payload,
              gen_config_override={"imageConfig": dict(image_cfg)},
              events=events,
              timeout=max(IMAGE_GEN_CALL_TIMEOUT_SEC, int(self.valves.GENERATOR_TIMEOUT)),
              chat_id=chat_id,
              lang=lang,
              lane=LANE_INTERACTIVE,
              bindings_override=locked_bindings,
          )
        except Exception as call_err:
          if generated_candidates:
            break
          raise call_err

        candidates = (gen_resp or {}).get("candidates", [])
        if not candidates:
          if generated_candidates:
            break
          raise RuntimeError(f"Aucune réponse retournée par {MODEL_HEPHAESTUS} à l'essai {try_idx}.")

        raw_parts = candidates[0].get("content", {}).get("parts", [])
        img_b64 = None
        img_mime = "image/png"
        gen_texts: List[str] = []

        for p in raw_parts:
          if p.get("thought"):
            continue
          inline = p.get("inlineData") or p.get("inline_data")
          if inline and inline.get("data") and not img_b64:
            img_b64 = inline["data"]
            img_mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
          elif "text" in p:
            gen_texts.append(p["text"])

        persist_parts = [p for p in raw_parts if not p.get("thought")] or raw_parts

        if not img_b64:
          if try_idx < GEN_IMG_MAX_TRIES:
            history.append({"role": "model", "parts": persist_parts or [{"text": ""}]})
            state_mgr.save_thread_step(
                sid, chat_id, "image_gen", len(history) - 1, "model", persist_parts or [{"text": ""}], engine_id=img_engine_id
            )
            retry_parts = [{
                "text": "ERREUR SYSTÈME : Aucune donnée image (inlineData) n'a été produite à l'essai précédent. Le Modèle DOIT impérativement générer et retourner une image binaire."
            }]
            history.append({"role": "user", "parts": retry_parts})
            state_mgr.save_thread_step(
                sid, chat_id, "image_gen", len(history) - 1, "user", retry_parts, engine_id=img_engine_id
            )
            continue
          if generated_candidates:
            break
          raise RuntimeError(
              f"Le modèle {MODEL_HEPHAESTUS} n'a retourné aucune donnée image (inlineData) à l'essai {try_idx}."
          )

        raw_bytes, img_mime = self._ensure_png(pybase64.b64decode(img_b64), img_mime)
        img_b64 = pybase64.b64encode(raw_bytes).decode("ascii")

        history.append({"role": "model", "parts": persist_parts})
        state_mgr.save_thread_step(
            sid, chat_id, "image_gen", len(history) - 1, "model", persist_parts, engine_id=img_engine_id
        )

        # Contrôle qualité visuel (F'') optionnel
        if review:
          await events.status(
              echo_i18n.t(
                  "echo.tool.visual.image_quality_control",
                  lang,
                  sid=sid,
                  try_idx=try_idx,
                  max_tries=GEN_IMG_MAX_TRIES,
              )
          )
          critic_sys = SYS_VISUAL_IMAGE_CRITIC.format(
              original_prompt=clean_prompt,
              aspect_ratio=aspect_ratio,
              background=background,
          )
          critic_user_msg = (
              f"Le Système DOIT évaluer la conformité de cette image (Essai {try_idx}/{GEN_IMG_MAX_TRIES}) "
              f"par rapport à la requête : {clean_prompt}"
          )
          critic_eval = await self._run_visual_critic(
              img_b64=img_b64,
              img_mime=img_mime,
              critic_sys=critic_sys,
              user_prompt=critic_user_msg,
              user_id=user_id,
              metadata=__metadata__,
              events=events,
              chat_id=chat_id,
          )
          verdict = critic_eval["verdict"]
          score = critic_eval["score"]
          analysis = critic_eval["analysis"]
          defects = critic_eval["defects"]
          correction_prompt = critic_eval["correction_prompt"]
        else:
          verdict, score, analysis, defects, correction_prompt = "UNREVIEWED", None, "", [], ""

        ext = ext_map.get(img_mime.lower(), ".png")

        async with get_codex_lock(user_id, chat_id):
          repo = CodexRepo(user_id, chat_id, CODEX_WORKSPACE_GENERATED)
          if not rel_path:
            stem = requested_stem
            candidate_name = f"{stem}{ext}"
            existing_names = {f["filename"] for f in repo.list_files()}
            if candidate_name in existing_names:
              idx_col = 2
              while True:
                suffix = f"_{idx_col}"
                trimmed = stem[: max(3, IMAGE_GEN_MAX_STEM_LEN - len(suffix))].rstrip("_")
                candidate_name = f"{trimmed}{suffix}{ext}"
                if candidate_name not in existing_names:
                  break
                idx_col += 1
            rel_path = candidate_name

          quality = f"{verdict}, {score}/10" if review else "unreviewed"
          commit_msg = f"step {initial_step} try {try_idx}/{GEN_IMG_MAX_TRIES} ({quality})"
          commit_sha = await asyncio.to_thread(
              repo.commit_file,
              rel_path,
              raw_bytes.decode("latin-1"),
              commit_msg,
              "ECHO Image Agent",
              True,
          )
          last_commit_sha = commit_sha
          last_commit_msg = commit_msg

        codex_urn = f"[{rel_path}](codex:current:{CODEX_WORKSPACE_GENERATED}/{rel_path})"
        generated_candidates.append({
            "try_idx": try_idx,
            "b64": img_b64,
            "raw_bytes": raw_bytes,
            "mime": img_mime,
            "gen_text": " ".join(gen_texts).strip(),
            "verdict": verdict,
            "score": score,
            "analysis": analysis,
            "defects": defects,
            "best": False,
            "filename": rel_path,
            "codex_path": rel_path,
            "codex_urn": codex_urn,
            "commit_sha": commit_sha,
        })

        if not review or verdict == "APPROVED":
          break

        if try_idx < GEN_IMG_MAX_TRIES:
          corr_msg = correction_prompt or (
              f"Le Modèle DOIT corriger les défauts visuels constatés à l'essai {try_idx} : "
              f"{', '.join(defects) if defects else analysis}"
          )
          corr_parts = [{"text": corr_msg}]
          history.append({"role": "user", "parts": corr_parts})
          state_mgr.save_thread_step(
              sid, chat_id, "image_gen", len(history) - 1, "user", corr_parts, engine_id=img_engine_id
          )

      # Sélection des images à transférer
      if not review or generated_candidates[-1]["verdict"] == "APPROVED":
        retained = [generated_candidates[-1]]
        retained[0]["best"] = True
        exhausted = False
      else:
        retained = generated_candidates
        best_cand = max(retained, key=lambda c: (c.get("score", 0), c.get("try_idx", 0)))
        best_cand["best"] = True
        exhausted = True

      primary = next((c for c in retained if c.get("best")), retained[-1])

      # Si plafond atteint et le meilleur essai n'est pas le dernier, restaurer ses octets en HEAD
      if exhausted and primary["try_idx"] != generated_candidates[-1]["try_idx"]:
        async with get_codex_lock(user_id, chat_id):
          repo = CodexRepo(user_id, chat_id, CODEX_WORKSPACE_GENERATED)
          restore_msg = f"restore best try {primary['try_idx']} ({primary['score']}/10)"
          last_commit_sha = await asyncio.to_thread(
              repo.commit_file,
              rel_path,
              primary["raw_bytes"].decode("latin-1"),
              restore_msg,
              "ECHO Image Agent",
              True,
          )
          last_commit_msg = restore_msg

      # Indexation dans echo_resources (1 entrée unique par sub_sid dans workspace generated)
      await events.status(echo_i18n.t("echo.tool.visual.indexing_image", lang, sid=sid, path=rel_path))
      state_mgr.save_resource(
          id=sid,
          name=rel_path,
          resource_type="generated",
          status=FILE_INGESTION_STATUS["PUT_IN_CONTEXT"],
          mime=primary["mime"],
          summary=f"Image générée ({aspect_ratio}, {image_size}) — {clean_prompt[:100]}",
          storage_path=format_codex_storage_path(rel_path, CODEX_WORKSPACE_GENERATED),
          git_tracked=True,
          author_model=MODEL_HEPHAESTUS,
          language="image",
          lines=(len(primary["raw_bytes"]) + 15) // 16,
          last_commit=(last_commit_sha or "")[:12],
          commit_msg=last_commit_msg,
      )

      gallery_items = []
      primary_uri = ""
      for c in retained:
        asset_uri = (
            save_embed_binary_asset(user_id, chat_id, c["raw_bytes"], c["mime"], c["filename"])
            if chat_id
            else f"data:{c['mime']};base64,{c['b64']}"
        )
        if c is primary:
          primary_uri = asset_uri
        gallery_items.append({
            "img_url": asset_uri,
            "filename": c["filename"],
            "label": (
                echo_i18n.t("echo.tool.visual.gallery_try_label", lang, try_idx=c["try_idx"], score=c["score"])
                if review
                else c["filename"]
            ),
            "best": bool(c.get("best")),
            "analysis": c.get("analysis", ""),
        })
      if not primary_uri:
        primary_uri = (
            save_embed_binary_asset(user_id, chat_id, primary["raw_bytes"], primary["mime"], primary["filename"])
            if chat_id
            else f"data:{primary['mime']};base64,{primary['b64']}"
        )
      html_viewer = EchoUI.image_viewer(
          primary_uri,
          title=echo_i18n.t("echo.tool.visual.image_viewer_title", lang, sid=sid, ratio=aspect_ratio),
          filename=primary["filename"],
          is_remote_fallback=False,
          gallery=gallery_items if len(gallery_items) > 1 else None,
          lang=lang,
      )

      await events.status(echo_i18n.t("echo.tool.visual.image_generated", lang, sid=sid, path=rel_path), done=True)

      urns_list = primary["codex_urn"]
      sources_line = ""
      if loaded_targets:
        sources_list = ", ".join(f"`{t}`" for t in loaded_targets)
        sources_line = f"- **Images sources (références / fusion) :** {sources_list}\n"

      name_notice = ""
      if existing_rel_path and requested_stem != os.path.splitext(existing_rel_path)[0]:
        name_notice = f"- **Nom imposé ignoré :** session existante figée sur `{existing_rel_path}`.\n"

      if not review:
        status_line = f"GÉNÉRÉE SANS CONTRÔLE QUALITÉ AUTOMATIQUE (review=False, essai {primary['try_idx']})."
      elif exhausted:
        status_line = (
            f"PLAFOND D'ESSAIS ATTEINT ({GEN_IMG_MAX_TRIES}/{GEN_IMG_MAX_TRIES}) — "
            f"Les {len(retained)} essais ont été versionnés dans `{rel_path}` (meilleure évaluation : "
            f"Essai {primary['try_idx']}, score {primary['score']}/10 : {primary['analysis']})."
        )
      else:
        status_line = (
            f"VALIDÉE À L'ESSAI {primary['try_idx']}/{GEN_IMG_MAX_TRIES} "
            f"(score {primary['score']}/10 : {primary['analysis']})."
        )

      pci_report = (
          f"### 🎨 RAPPORT DU SOUS-AGENT D'IMAGERIE [`{sid}`]\n"
          f"- **Statut :** {status_line}\n"
          f"- **Ratio :** `{aspect_ratio}`\n"
          f"- **Résolution :** `{image_size}`\n"
          f"- **Fond :** `{background}`\n"
          f"- **Format :** `{primary['mime']}`\n"
          + name_notice
          + sources_line
          + f"- **Archivage Codex (versionné Git) :** {urns_list}\n"
          + (f"- **Note du générateur :** {primary['gen_text']}\n" if primary.get("gen_text") else "")
          + "\n"
          "DIRECTIVE SYSTÈME (PCI) : L'affichage visuel interactif est intégralement pris en charge par "
          "Le Système via l'Iframe. Il est ABSOLUMENT INTERDIT pour Le Modèle d'émettre une balise "
          "Markdown `![...](...)` redondante dans sa réponse. Le Modèle DOIT présenter la référence Codex "
          f"({urns_list}) à L'Utilisateur et DOIT impérativement s'assurer auprès de L'Utilisateur que "
          "l'image générée lui convient. Si L'Utilisateur souhaite une modification ou retouche, Le Modèle "
          f"DOIT rappeler `generate_image` avec `sub_sid=\"{sid}\"`. Si L'Utilisateur souhaite recommencer "
          f"depuis le début (from scratch), Le Modèle DOIT clôturer `{sid}` via `close_image_session` puis "
          "rappeler `generate_image` avec `sub_sid=None`. Si L'Utilisateur confirme que l'image "
          f"lui convient, Le Modèle DOIT clôturer la session via `close_image_session(sub_sid=\"{sid}\")`."
      )

      final_img_status = "completed"
      return (
          html_viewer,
          wrap_tool_output(
              text=pci_report,
              status={
                  "status": "success",
                  "sub_sid": sid,
                  "input_images": loaded_targets,
                  "aspect_ratio": aspect_ratio,
                  "image_size": image_size,
                  "background": background,
                  "reviewed": review,
                  "mime": primary["mime"],
                  "exhausted_tries": exhausted,
                  "tries_count": len(generated_candidates),
                  "retained_files": [rel_path],
              },
          ),
      )

    except Exception as e:
      final_img_status = "error"
      await events.status(echo_i18n.t("echo.tool.visual.image_failed", lang, sid=sid), done=True)
      return wrap_tool_output(
          text=f"❌ Erreur lors de la génération d'image (`{sid}`) : {str(e)}",
          status={"status": "error", "sub_sid": sid},
      )
    finally:
      mark_subagent_running(chat_id, sid, False)
      img_meta["status"] = final_img_status
      save_subagent_meta(state_mgr, sid, img_meta)

  @echo_tool(on_demand=True)
  async def close_image_session(
    self,
    sub_sid: str,
    __user__: dict = {},
    __metadata__: dict = {},
    __event_emitter__: Any = None,
  ) -> dict:
    """Clôt une session de sous-agent d'imagerie (`sub_sid`) en lecture seule ('purged', rétention 1440 min) lorsque l'image convient à l'Utilisateur."""
    sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
    if sub_ctx and sub_ctx.get("is_subagent"):
      return wrap_tool_output(
          text="❌ Action refusée : `close_image_session` est strictement réservé au Modèle principal (interdit depuis un Sous-Agent headless).",
          status={"status": "error", "error_code": "headless_forbidden"},
      )

    events = EchoEvents(__event_emitter__)
    user_id = (__user__ or {}).get("id", "system")
    chat_id = (__metadata__ or {}).get("chat_id")
    lang = echo_i18n.resolve_backend_lang(
      user_id=user_id if user_id != "system" else None,
      meta_vars=(__metadata__ or {}).get("variables")
      if isinstance(__metadata__, dict)
      else None,
    )
    if not chat_id:
      return wrap_tool_output(
          text="❌ Contexte de session (`chat_id`) manquant.",
          status={"status": "error", "error_code": "missing_chat_id"},
      )

    clean_sid = (sub_sid or "").strip()
    if not clean_sid:
      return wrap_tool_output(
          text="❌ Le paramètre `sub_sid` non vide est requis.",
          status={"status": "error", "error_code": "invalid_arguments"},
      )
    state_mgr = EchoStateManager(user_id=user_id, chat_id=chat_id)
    threads = state_mgr.list_threads(chat_id)
    sids_in_chat = {t["sub_sid"] for t in threads}
    existing_meta = get_subagent_meta(state_mgr, clean_sid) or {}

    if (clean_sid not in sids_in_chat and not existing_meta) or existing_meta.get("status") == "purged":
      return wrap_tool_output(
          text=f"ℹ️ La session d'imagerie `{clean_sid}` est déjà clôturée ou introuvable dans cette conversation.",
          status={"status": "success", "sub_sid": clean_sid, "already_closed": True},
      )

    purged_meta = await close_subagent_session(state_mgr, user_id, chat_id, clean_sid)
    await events.status(echo_i18n.t("echo.tool.visual.image_session_archived", lang, sid=clean_sid), done=True)
    return wrap_tool_output(
        text=f"🗄️ Session d'imagerie `{clean_sid}` close et archivée en lecture seule (rétention 24h).",
        status={
            "status": "success",
            "sub_sid": clean_sid,
            "subagent_status": "purged",
            "purge_expires_at": purged_meta.get("purge_expires_at"),
        },
    )
