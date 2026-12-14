# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Desktop Lib
author: ECHO Framework
version: 6.42.4.1
description: Composant système interne : ECHO Desktop Lib (observateur & pilote Bureau Distant B2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.42.4.1: Gestion 6e mode remote_console (desktop_remote_console), outil desktop_clipboard_read, filtrage clipboard_enabled dans DesktopToolDispatcher et i18n desktop_clipboard_disabled.
# 6.41.12.1: Exposition session_locked, support repeat (1..50) sur desktop_press_key, garde caret/ANSI use_press_key sur desktop_type_text et mapping/abort desktop_session_locked.
# 6.41.8.1: Passage de la capture post-action en opt-in sur paramètre return_screenshot=False par défaut (filtré hors RPC Go) et bascule _last_was_inspect conditionnelle.
# 6.41.6.1: Durcissement anti-hallucination Desktop : statut "injected" sur actions HID, détection d'écran inchangé (screen_changed/_unchanged_streak) et mapping desktop_uipi_blocked i18n.
# 6.41.0.2: Factorisation de prune_desktop_heavy_context vers echo_core.prune_inline_media_history.

import asyncio
import base64
import copy
import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import orjson

from echo_constants import (
    DESKTOP_AI_CONTROL_MODES,
    DESKTOP_AI_OBSERVE_MODES,
    DESKTOP_MODE_LOCAL_ONLY,
    DESKTOP_MODE_REMOTE_CONSOLE,
    DESKTOP_MODE_USER_VIEW,
    DESKTOP_MUTATING_ACTIONS,
    DESKTOP_OBSERVE_DEFAULT_DURATION_SEC,
    DESKTOP_OBSERVE_MAX_DURATION_SEC,
    DESKTOP_OBSERVE_MIN_DURATION_SEC,
    DESKTOP_PRUNE_KEEP_TAIL_MESSAGES,
    DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
    DESKTOP_WAIT_MAX_MS,
    ECHO_DESKTOP_ACT_THINKING_LEVEL,
    ECHO_DESKTOP_INSPECT_THINKING_LEVEL,
    ECHO_MAX_CONTEXT_SIZE,
    ECHO_MAX_PARALLEL_TOOLS_PER_TURN,
    ECHO_VIDEO_DEFAULT_FPS,
    ECHO_VIDEO_MAX_FPS,
    ECHO_VIDEO_MIN_FPS,
    get_generation_config,
    normalize_desktop_mode,
)
from echo_core import prune_inline_media_history
from echo_desktop_hub import (
    DesktopAccessDeniedError,
    DesktopInvalidMonitorError,
    DesktopOfflineError,
    get_desktop_hub,
)
from echo_state_manager import EchoStateManager
from echo_window_manager import get_window_manager

try:
    import echo_i18n
except ImportError:
    echo_i18n = None

logger = logging.getLogger(__name__)


def _with_return_screenshot_param(tool_schema: dict) -> dict:
    """Injecte le paramètre optionnel return_screenshot dans un schéma d'outil."""
    enriched = copy.deepcopy(tool_schema)
    params = enriched.setdefault("parameters", {"type": "object", "properties": {}})
    props = params.setdefault("properties", {})
    props["return_screenshot"] = {
        "type": "boolean",
        "description": "Si true, capture et joint une capture d'écran après exécution (défaut false).",
    }
    return enriched


DESKTOP_OBSERVE_TOOLS_SCHEMA: List[dict] = [
    {
        "name": "desktop_screenshot",
        "description": (
            "Capture une image du moniteur actif du poste distant. "
            "Optionnel : passer region=[x1, y1, x2, y2] en 0..1000 pour un zoom HD natif."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "region": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "[x1, y1, x2, y2] en 0..1000 pour zoom HD natif",
                },
                "monitor_id": {
                    "type": "integer",
                    "description": "Identifiant du moniteur à capturer (optionnel).",
                },
            },
        },
    },
    {
        "name": "desktop_list_monitors",
        "description": "Liste les écrans disponibles sur le poste distant et indique l'écran actif.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    _with_return_screenshot_param({
        "name": "desktop_select_monitor",
        "description": "Sélectionne le moniteur actif pour les prochaines captures et actions.",
        "parameters": {
            "type": "object",
            "properties": {
                "monitor_id": {
                    "type": "integer",
                    "description": "Identifiant numérique du moniteur cible.",
                },
            },
            "required": ["monitor_id"],
        },
    }),
    {
        "name": "desktop_observe",
        "description": (
            "Capture un extrait vidéo + audio système fMP4 en RAM et retourne immédiatement un rapport "
            "textuel horodaté (sans état). Utilisable seul ou dans le même tour que des actions mutantes "
            "pour observer visuellement et auditivement leur effet."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Question précise sur ce qu'il faut observer à l'écran et/ou entendre dans l'audio."
                    ),
                },
                "duration_sec": {
                    "type": "number",
                    "description": (
                        f"Durée d'observation en secondes (défaut {DESKTOP_OBSERVE_DEFAULT_DURATION_SEC:g}, "
                        f"borné [{DESKTOP_OBSERVE_MIN_DURATION_SEC:g}, {DESKTOP_OBSERVE_MAX_DURATION_SEC:g}] ; "
                        "si couplé à des actions dans le même tour, correspond au délai d'attente final après la dernière action)."
                    ),
                },
                "fps": {
                    "type": "number",
                    "description": (
                        f"Fréquence d'échantillonnage vidéo Gemini à 2 décimales dans "
                        f"[{ECHO_VIDEO_MIN_FPS:g}, {ECHO_VIDEO_MAX_FPS:g}] (défaut {ECHO_VIDEO_DEFAULT_FPS:g})."
                    ),
                },
                "include_audio": {
                    "type": "boolean",
                    "description": "Inclure l'audio système WASAPI loopback (défaut True).",
                },
                "monitor_id": {
                    "type": "string",
                    "description": "Identifiant du moniteur cible (optionnel).",
                },
            },
            "required": ["query"],
        },
    },
]


DESKTOP_CONTROL_TOOLS_SCHEMA: List[dict] = [
    _with_return_screenshot_param(_schema)
    for _schema in [
        {
            "name": "desktop_click",
            "description": "Clique aux coordonnées normalisées (x, y) dans 0..1000 sur le moniteur actif.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "Coordonnée horizontale normalisée (0..1000)."},
                    "y": {"type": "number", "description": "Coordonnée verticale normalisée (0..1000)."},
                    "button": {
                        "type": "string",
                        "enum": ["left", "right", "middle"],
                        "description": "Bouton de souris (défaut left).",
                    },
                    "clicks": {"type": "integer", "description": "Nombre de clics (ex: 1 ou 2)."},
                },
                "required": ["x", "y"],
            },
        },
        {
            "name": "desktop_move",
            "description": "Déplace le curseur aux coordonnées normalisées (x, y) dans 0..1000.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "Coordonnée horizontale normalisée (0..1000)."},
                    "y": {"type": "number", "description": "Coordonnée verticale normalisée (0..1000)."},
                },
                "required": ["x", "y"],
            },
        },
        {
            "name": "desktop_drag",
            "description": "Effectue un glisser-déposer de (x1, y1) vers (x2, y2) en coordonnées normalisées 0..1000.",
            "parameters": {
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "description": "Départ X normalisé (0..1000)."},
                    "y1": {"type": "number", "description": "Départ Y normalisé (0..1000)."},
                    "x2": {"type": "number", "description": "Arrivée X normalisé (0..1000)."},
                    "y2": {"type": "number", "description": "Arrivée Y normalisé (0..1000)."},
                    "button": {
                        "type": "string",
                        "enum": ["left", "right", "middle"],
                        "description": "Bouton maintenu pendant le glisser (défaut left).",
                    },
                },
                "required": ["x1", "y1", "x2", "y2"],
            },
        },
        {
            "name": "desktop_type_text",
            "description": "Saisit du texte littéral dans le champ actif. Les retours à la ligne valident par la touche Entrée. Toute touche spéciale ou combinaison (Ctrl+C pour interrompre, flèches, Début/Fin, PageUp/PageDown, Échap, Tab, F1-F12) DOIT passer par desktop_press_key, jamais par une notation ^C/^M ou une séquence ANSI.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Texte exact à saisir."},
                },
                "required": ["text"],
            },
        },
        {
            "name": "desktop_press_key",
            "description": "Envoie une touche ou combinaison réelle (ex: 'enter', 'ctrl+c', 'alt+tab', 'home', 'end', 'left', 'pageup', 'esc', 'f5', 'win+r').",
            "parameters": {
                "type": "object",
                "properties": {
                    "combo": {"type": "string", "description": "Touche ou combinaison de touches."},
                    "repeat": {"type": "integer", "description": "Nombre de répétitions (1..50, défaut 1, ex: 10 × 'left')."},
                },
                "required": ["combo"],
            },
        },
        {
            "name": "desktop_scroll",
            "description": "Fait défiler la fenêtre aux coordonnées optionnelles (x, y) avec les deltas (dx, dy).",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "Coordonnée X normalisée (0..1000)."},
                    "y": {"type": "number", "description": "Coordonnée Y normalisée (0..1000)."},
                    "dx": {"type": "number", "description": "Défilement horizontal."},
                    "dy": {"type": "number", "description": "Défilement vertical (négatif=bas, positif=haut)."},
                },
            },
        },
        {
            "name": "desktop_wait",
            "description": f"Suspend l'exécution pendant ms millisecondes (plafonné à {DESKTOP_WAIT_MAX_MS} ms).",
            "parameters": {
                "type": "object",
                "properties": {
                    "ms": {"type": "integer", "description": f"Durée d'attente en ms (0..{DESKTOP_WAIT_MAX_MS})."},
                },
            },
        },
        {
            "name": "desktop_clipboard_write",
            "description": "Écrit une chaîne dans le presse-papiers du poste distant.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Contenu texte à placer dans le presse-papiers."},
                },
                "required": ["text"],
            },
        },
        {
            "name": "desktop_clipboard_read",
            "description": (
                "Lit le contenu texte actuel du presse-papiers du poste distant "
                "(requiert agent_control et le switch Clipboard activé)."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    ]
]

_RETURN_SCREENSHOT_ELIGIBLE_TOOLS = frozenset(
    {s["name"] for s in DESKTOP_CONTROL_TOOLS_SCHEMA} | {"desktop_select_monitor"}
)


_TOOL_TO_RPC_ACTION: Dict[str, str] = {
    "desktop_screenshot": "screenshot",
    "desktop_list_monitors": "list_monitors",
    "desktop_select_monitor": "select_monitor",
    "desktop_observe": "observe_clip",
    "desktop_click": "click",
    "desktop_move": "move",
    "desktop_drag": "drag",
    "desktop_type_text": "type_text",
    "desktop_press_key": "press_key",
    "desktop_scroll": "scroll",
    "desktop_wait": "wait",
    "desktop_clipboard_write": "clipboard_write",
    "desktop_clipboard_read": "clipboard_read",
}


def _clamp_observe_duration_and_fps(
    duration_sec: Any,
    fps: Any,
    include_audio: bool,
    default_duration: float = DESKTOP_OBSERVE_DEFAULT_DURATION_SEC,
) -> Tuple[float, float]:
    try:
        raw_fps = float(ECHO_VIDEO_DEFAULT_FPS if fps is None else fps)
    except (TypeError, ValueError):
        raw_fps = ECHO_VIDEO_DEFAULT_FPS
    effective_fps = round(max(ECHO_VIDEO_MIN_FPS, min(ECHO_VIDEO_MAX_FPS, raw_fps)), 2)

    target_budget = int(ECHO_MAX_CONTEXT_SIZE * 0.65)
    tokens_per_sec = 258.0 * effective_fps + (32.0 if include_audio else 0.0)
    max_dur_tokens = min(
        DESKTOP_OBSERVE_MAX_DURATION_SEC,
        max(1.0, float(int(target_budget / max(tokens_per_sec, 1.0)))),
    )
    try:
        raw_dur = float(default_duration if duration_sec is None else duration_sec)
    except (TypeError, ValueError):
        raw_dur = float(default_duration)
    eff_dur = max(DESKTOP_OBSERVE_MIN_DURATION_SEC, min(max_dur_tokens, raw_dur))
    return eff_dur, effective_fps


async def observe_desktop_clip(
    user_id: str,
    device_id: Optional[str] = None,
    query: str = "",
    duration_sec: float = 5.0,
    fps: float = ECHO_VIDEO_DEFAULT_FPS,
    include_audio: bool = True,
    monitor_id: Optional[str] = None,
    video_bytes: Optional[bytes] = None,
    clip_meta: Optional[Dict[str, Any]] = None,
    model_id: str = "MODEL_APOLLO",
    chat_id: Optional[str] = None,
    lang: Optional[str] = None,
    hub: Any = None,
) -> Dict[str, Any]:
    """Capture (si absent) et analyse sans état un clip vidéo/audio fMP4 en RAM via Gemini."""
    clean_query = str(query or "").strip()
    if not clean_query:
        return {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "Le paramètre query est requis pour observer le bureau.",
        }

    eff_include_audio = bool(True if include_audio is None else include_audio)
    eff_dur, effective_fps = _clamp_observe_duration_and_fps(
        duration_sec=duration_sec,
        fps=fps,
        include_audio=eff_include_audio,
        default_duration=5.0,
    )

    res: Optional[Dict[str, Any]] = None
    b64_data: Optional[str] = None
    try:
        if video_bytes is None:
            resolved_dev_id = (device_id or "").strip()
            if not resolved_dev_id:
                dev, err_code, err_msg = resolve_target_desktop(
                    user_id,
                    None,
                    require_online=True,
                    require_ai_observe=True,
                    chat_id=chat_id,
                )
                if err_code or not dev:
                    return {
                        "ok": False,
                        "error_code": err_code or "desktop_unavailable",
                        "error": err_msg or "PC distant indisponible.",
                    }
                resolved_dev_id = str(dev.get("device_id") or "")

            rpc_params: Dict[str, Any] = {
                "duration_sec": eff_dur,
                "fps": effective_fps,
                "include_audio": eff_include_audio,
            }
            if monitor_id is not None and str(monitor_id).strip() != "":
                try:
                    rpc_params["monitor_id"] = int(monitor_id)
                except (TypeError, ValueError):
                    rpc_params["monitor_id"] = str(monitor_id).strip()

            target_hub = hub or get_desktop_hub()
            try:
                res = await target_hub.send_rpc(
                    user_id,
                    resolved_dev_id,
                    "observe_clip",
                    rpc_params,
                    timeout_sec=max(DESKTOP_RPC_DEFAULT_TIMEOUT_SEC, eff_dur + 25.0),
                    chat_id=chat_id,
                )
            except DesktopAccessDeniedError as exc:
                return {"ok": False, "error_code": exc.error_code, "error": str(exc)}
            except DesktopOfflineError as exc:
                return {"ok": False, "error_code": exc.error_code or "desktop_offline", "error": str(exc)}
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "error_code": "desktop_timeout",
                    "error": "Délai dépassé lors de la capture du clip d'observation.",
                }
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                return {"ok": False, "error_code": "desktop_rpc_error", "error": str(exc)}

            if not isinstance(res, dict) or not res.get("ok"):
                err_c = str(
                    (res.get("error_code") if isinstance(res, dict) else None)
                    or "desktop_observe_failed"
                )
                err_m = str(
                    ((res.get("error") or res.get("message")) if isinstance(res, dict) else None)
                    or "Échec de la capture vidéo d'observation."
                )
                return {"ok": False, "error_code": err_c, "error": err_m}

            video_bytes = res.get("video_bytes")
            meta_src: Dict[str, Any] = res
        else:
            meta_src = clip_meta if isinstance(clip_meta, dict) else {}

        if not video_bytes:
            return {
                "ok": False,
                "error_code": "empty_clip",
                "error": "Le clip fMP4 capturé est vide.",
            }

        audio_included = bool(meta_src.get("audio_included", eff_include_audio))
        clip_size_bytes = int(meta_src.get("size_bytes") or len(video_bytes))
        clip_duration_sec = float(meta_src.get("duration_sec") or eff_dur)
        truncated_by_size = bool(meta_src.get("truncated_by_size", False))

        b64_data = base64.b64encode(video_bytes).decode("ascii")
        audio_note = (
            "Analyse conjointement le flux vidéo et la piste audio système."
            if audio_included
            else "Analyse le flux vidéo (sans piste audio)."
        )
        prompt_text = (
            f"{audio_note}\n"
            f"Question d'observation : {clean_query}\n\n"
            "Consignes de réponse :\n"
            "- Fournis un rapport factuel, précis et directement exploitable.\n"
            "- Inclus des horodatages précis au format [MM:SS] ou [00:SS.d] pour chaque événement visuel ou sonore clé.\n"
            "- Ne mentionne aucun élément non observé dans l'extrait."
        )
        eff_model = model_id or "MODEL_APOLLO"
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "inlineData": {"mimeType": "video/mp4", "data": b64_data},
                            "videoMetadata": {"fps": effective_fps},
                        },
                        {"text": prompt_text},
                    ],
                }
            ],
            "generationConfig": get_generation_config(eff_model),
        }

        from echo_gemini_client import EchoGeminiClient, describe_empty_llm_response

        resp = await EchoGeminiClient.call(
            target_model=eff_model,
            payload=payload,
            user_id=user_id,
            chat_id=chat_id,
            lang=lang,
        )
        target = resp.get("response", {}) if isinstance(resp, dict) and "response" in resp else resp
        candidates = (target.get("candidates") or []) if isinstance(target, dict) else []
        if not candidates or not isinstance(candidates[0], dict):
            diag = describe_empty_llm_response(target if isinstance(target, dict) else {})
            err_msg = diag.get("summary") or "Réponse vide du modèle d'observation."
            return {"ok": False, "error_code": "empty_llm_response", "error": err_msg}

        raw_parts = (candidates[0].get("content") or {}).get("parts") or []
        analysis_chunks = [
            str(p.get("text") or "")
            for p in raw_parts
            if isinstance(p, dict) and not p.get("thought") and p.get("text")
        ]
        analysis_text = "\n".join(c.strip() for c in analysis_chunks if c.strip()).strip()
        if not analysis_text:
            return {
                "ok": False,
                "error_code": "empty_llm_response",
                "error": "Le modèle d'observation n'a retourné aucun texte exploitable.",
            }

        return {
            "ok": True,
            "analysis": analysis_text,
            "duration_sec": clip_duration_sec,
            "fps": effective_fps,
            "audio_included": audio_included,
            "size_bytes": clip_size_bytes,
            "truncated_by_size": truncated_by_size,
        }
    finally:
        video_bytes = None
        b64_data = None
        if isinstance(res, dict):
            res.pop("video_bytes", None)


_FORBIDDEN_CARET_KEY_RE = re.compile(r"^\^[A-Za-z@\[\\\]^_?]$")


def _is_forbidden_key_text(text: str) -> bool:
    if not text:
        return False
    return "\x1b" in text or bool(_FORBIDDEN_CARET_KEY_RE.fullmatch(text.strip()))


def list_user_desktops(user_id: str) -> List[Dict[str, Any]]:
    """Retourne la liste fusionnée SQLite + live Hub des appareils Desktop sûrs d'un utilisateur."""
    if not user_id:
        return []
    devices = EchoStateManager(user_id=user_id, chat_id="").list_desktop_devices()
    live_map = get_desktop_hub().list_user_live_states(user_id)
    results: List[Dict[str, Any]] = []
    for dev in devices:
        dev_id = str(dev.get("device_id") or "")
        if not dev_id:
            continue
        live = live_map.get(dev_id) or {}
        online = bool(live.get("online", False))
        mode = normalize_desktop_mode(live.get("mode")) if online else DESKTOP_MODE_LOCAL_ONLY
        results.append({
            "device_id": dev_id,
            "name": str(dev.get("name") or ""),
            "os_info": str(dev.get("os_info") or ""),
            "agent_version": str(live.get("agent_version") or dev.get("agent_version") or ""),
            "online": online,
            "mode": mode,
            "ai_can_observe": mode in DESKTOP_AI_OBSERVE_MODES,
            "ai_can_control": mode in DESKTOP_AI_CONTROL_MODES,
            "monitor_id": int(live.get("monitor_id") or 0) if online else 0,
            "monitors": list(live.get("monitors") or []) if online else [],
            "active_encoder": str(live.get("active_encoder") or "") if online else "",
            "audio_active": bool(live.get("audio_active", False)) if online else False,
            "session_locked": bool(live.get("session_locked")) if online else False,
            "clipboard_enabled": bool(live.get("clipboard_enabled", False)) if online else False,
            "bound_chat_id": live.get("bound_chat_id") if online else None,
            "token_expired": bool(dev.get("token_expired", False)),
            "last_seen_at": int(dev.get("last_seen_at") or 0),
            "revoked_at": int(dev.get("revoked_at") or 0),
        })
    return results


def _format_desktop_list(devices: List[Dict[str, Any]]) -> str:
    return ", ".join(
        f"{d.get('name') or d.get('device_id')} ({d.get('device_id')})"
        for d in devices
    )


def _blocked_mode_error_code(mode: str) -> str:
    if mode == DESKTOP_MODE_REMOTE_CONSOLE:
        return "desktop_remote_console"
    if mode == DESKTOP_MODE_USER_VIEW:
        return "desktop_user_view"
    return "desktop_local_only"


def _mode_blocked_instruction(device_label: str, mode: str) -> str:
    if mode == DESKTOP_MODE_REMOTE_CONSOLE:
        return (
            f"Le PC distant « {device_label} » est en mode Remote Console "
            "(consoles terminales uniquement, accès visuel et pilotage Bureau désactivés). "
            "Activez Agent View, User Control ou Agent Control dans ECHO-UI ou via le Tray Windows."
        )
    if mode == DESKTOP_MODE_USER_VIEW:
        return (
            f"Le PC distant « {device_label} » est en mode User View (flux visuel réservé à l'utilisateur). "
            "Activez Agent View, User Control ou Agent Control dans ECHO-UI ou via le Tray Windows."
        )
    return (
        f"Le PC distant « {device_label} » est en mode Local Only. "
        "Activez Agent View, User Control ou Agent Control dans ECHO-UI ou via le Tray Windows."
    )


def resolve_target_desktop(
    user_id: str,
    device_id: Optional[str] = None,
    require_online: bool = True,
    require_ai_observe: bool = False,
    require_non_private: Optional[bool] = None,
    chat_id: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """Résout le PC distant cible selon device_id, statut en ligne et matrice à 6 modes."""
    eff_require_observe = bool(require_ai_observe or (require_non_private is True))
    all_devices = list_user_desktops(user_id)
    active_devices = [d for d in all_devices if not bool(d.get("revoked_at"))]
    target = (device_id or "").strip()

    chosen: Optional[Dict[str, Any]] = None
    if target:
        for dev in active_devices:
            if str(dev.get("device_id") or "") == target:
                chosen = dev
                break
        if chosen is None:
            low_target = target.lower()
            for dev in active_devices:
                if str(dev.get("name") or "").strip().lower() == low_target:
                    chosen = dev
                    break
        if chosen is None:
            for dev in all_devices:
                if bool(dev.get("revoked_at")) and (
                    str(dev.get("device_id") or "") == target
                    or str(dev.get("name") or "").strip().lower() == target.lower()
                ):
                    return None, "desktop_revoked", f"PC distant révoqué : {target}"
            try:
                all_with_revoked = EchoStateManager(
                    user_id=user_id, chat_id=""
                ).list_desktop_devices(include_revoked=True)
                for raw in all_with_revoked:
                    if bool(raw.get("revoked_at")) and (
                        str(raw.get("device_id") or "") == target
                        or str(raw.get("name") or "").strip().lower() == target.lower()
                    ):
                        return None, "desktop_revoked", f"PC distant révoqué : {target}"
            except Exception:
                pass
            return None, "device_not_found", f"PC distant introuvable : {target}"
    else:
        if require_online:
            online_devs = [d for d in active_devices if d.get("online")]
            if not online_devs:
                return (
                    None,
                    "desktop_offline",
                    "Aucun PC distant en ligne. Vérifiez que EchoDesktopAgent est démarré.",
                )
            if eff_require_observe:
                allowed_devs = [
                    d for d in online_devs if d.get("mode") in DESKTOP_AI_OBSERVE_MODES
                ]
                if len(online_devs) == 1:
                    m = normalize_desktop_mode(online_devs[0].get("mode"))
                    if m not in DESKTOP_AI_OBSERVE_MODES:
                        lbl = str(online_devs[0].get("name") or online_devs[0].get("device_id"))
                        err_c = _blocked_mode_error_code(m)
                        return None, err_c, _mode_blocked_instruction(lbl, m)
                    chosen = online_devs[0]
                elif len(allowed_devs) == 1:
                    chosen = allowed_devs[0]
                elif len(allowed_devs) > 1:
                    clean_cid = str(chat_id or "").strip()
                    if clean_cid:
                        usable_devs = [
                            d
                            for d in allowed_devs
                            if not str(d.get("bound_chat_id") or "").strip()
                            or str(d.get("bound_chat_id") or "").strip() == clean_cid
                        ]
                        if len(usable_devs) == 1:
                            chosen = usable_devs[0]
                        elif len(usable_devs) == 0:
                            return (
                                None,
                                "desktop_bound_to_other_chat",
                                (
                                    "Ce PC distant est actuellement lié à une autre conversation. "
                                    "Demandez à L'Utilisateur de cliquer sur « Utiliser ici » dans l'onglet "
                                    "Bureau distant de cette conversation ou de repasser le PC en Local Only."
                                ),
                            )
                        else:
                            return (
                                None,
                                "desktop_ambiguous",
                                (
                                    f"Plusieurs PC distants accessibles sont en ligne : "
                                    f"{_format_desktop_list(usable_devs)}. Précisez device_id."
                                ),
                            )
                    else:
                        return (
                            None,
                            "desktop_ambiguous",
                            (
                                f"Plusieurs PC distants accessibles sont en ligne : "
                                f"{_format_desktop_list(allowed_devs)}. Précisez device_id."
                            ),
                        )
                else:
                    modes_set = {
                        normalize_desktop_mode(d.get("mode"))
                        for d in online_devs
                    }
                    err_c = (
                        _blocked_mode_error_code(next(iter(modes_set)))
                        if len(modes_set) == 1
                        else "desktop_local_only"
                    )
                    return (
                        None,
                        err_c,
                        (
                            f"Aucun PC en ligne n'autorise l'observation IA ({_format_desktop_list(online_devs)}). "
                            "Activez Agent View, User Control ou Agent Control dans ECHO-UI ou le Tray Windows."
                        ),
                    )
            else:
                if len(online_devs) == 1:
                    chosen = online_devs[0]
                else:
                    return (
                        None,
                        "desktop_ambiguous",
                        (
                            f"Plusieurs PC distants sont en ligne : "
                            f"{_format_desktop_list(online_devs)}. Précisez device_id."
                        ),
                    )
        else:
            if not active_devices:
                return None, "device_not_found", "Aucun PC distant appairé disponible."
            if len(active_devices) == 1:
                chosen = active_devices[0]
            else:
                online_devs = [d for d in active_devices if d.get("online")]
                if len(online_devs) == 1:
                    chosen = online_devs[0]
                else:
                    pool = online_devs if len(online_devs) > 1 else active_devices
                    return (
                        None,
                        "desktop_ambiguous",
                        (
                            f"Plusieurs PC distants disponibles : "
                            f"{_format_desktop_list(pool)}. Précisez device_id."
                        ),
                    )

    lbl = str(chosen.get("name") or chosen.get("device_id") or "")
    if require_online and not chosen.get("online"):
        return None, "desktop_offline", f"Le PC distant « {lbl} » est actuellement hors ligne."
    if eff_require_observe and chosen.get("mode") not in DESKTOP_AI_OBSERVE_MODES:
        m = normalize_desktop_mode(chosen.get("mode"))
        err_c = _blocked_mode_error_code(m)
        return None, err_c, _mode_blocked_instruction(lbl, m)
    if eff_require_observe:
        clean_cid = str(chat_id or "").strip()
        bound_cid = str(chosen.get("bound_chat_id") or "").strip()
        if clean_cid and bound_cid and bound_cid != clean_cid:
            return (
                None,
                "desktop_bound_to_other_chat",
                (
                    "Ce PC distant est actuellement lié à une autre conversation. "
                    "Demandez à L'Utilisateur de cliquer sur « Utiliser ici » dans l'onglet "
                    "Bureau distant de cette conversation ou de repasser le PC en Local Only."
                ),
            )
    return chosen, None, None


async def open_desktop_ui_tab(
    user_id: str,
    chat_id: str,
    device_id: str,
    device_name: str = "",
    events: Any = None,
) -> Dict[str, Any]:
    """Ouvre ou focalise l'onglet Bureau distant côté client exclusivement pour user_id."""
    payload = {"deviceId": device_id, "name": device_name or device_id}
    await get_window_manager().send_to_user(
        user_id,
        {
            "type": "echo_open_tab",
            "chat_id": chat_id,
            "kind": "echo-desktop",
            "payload": payload,
        },
    )
    if events is not None and hasattr(events, "emit_execute"):
        detail_json = orjson.dumps(
            {"kind": "echo-desktop", "chatId": chat_id, "payload": payload}
        ).decode("utf-8")
        await events.emit_execute(
            f"window.dispatchEvent(new CustomEvent('echo:open-tab', {{ detail: {detail_json} }}));"
        )
    return payload


def prune_desktop_heavy_context(
    history_list: List[dict],
    keep_tail: int = DESKTOP_PRUNE_KEEP_TAIL_MESSAGES,
) -> None:
    """Élague les inlineData anciens de l'historique Desktop tout en préservant texte et functionResponse."""
    prune_inline_media_history(history_list, keep_tail=keep_tail)


def format_desktop_context_summary(ready_info: Dict[str, Any]) -> str:
    """Formate de façon concise les moniteurs, l'écran actif, le mode et les dimensions initiales."""
    dev = ready_info.get("device") if isinstance(ready_info, dict) else {}
    shot = ready_info.get("initial_screenshot") if isinstance(ready_info, dict) else {}
    if not isinstance(dev, dict):
        dev = {}
    if not isinstance(shot, dict):
        shot = {}
    monitors = dev.get("monitors") or shot.get("monitors") or []
    active_mid = dev.get("monitor_id", shot.get("monitor_id", 0))
    mode = normalize_desktop_mode(dev.get("mode"))

    mon_parts: List[str] = []
    for mon in monitors:
        if not isinstance(mon, dict):
            continue
        m_id = mon.get("id", 0)
        m_name = mon.get("name") or f"Monitor {m_id}"
        w = mon.get("width") or "?"
        h = mon.get("height") or "?"
        tag = " [principal]" if mon.get("primary") else ""
        active_tag = " [actif]" if m_id == active_mid else ""
        mon_parts.append(f"#{m_id} {m_name} ({w}x{h}){tag}{active_tag}")

    monitors_str = "; ".join(mon_parts) if mon_parts else f"#{active_mid}"
    shot_w = shot.get("width")
    shot_h = shot.get("height")
    shot_dim = f", capture initiale {shot_w}x{shot_h}" if shot_w and shot_h else ""
    return f"mode={mode}, monitor_id={active_mid}{shot_dim} | Écrans : {monitors_str}"


_DESKTOP_INJECTED_STATUS_ACTIONS = DESKTOP_MUTATING_ACTIONS - frozenset({"wait", "clipboard_read"})
_DESKTOP_EFFECT_CHECK_ACTIONS = frozenset({"click", "drag", "type_text", "press_key", "scroll"})
_DESKTOP_UNCHANGED_ERR_THRESHOLD = 2


class DesktopToolDispatcher:
    """Dispatcher spécialisé (Protocol ToolDispatcher) pour l'agent Bureau Distant B2."""

    def __init__(
        self,
        sid: str,
        device_id: Optional[str],
        chat_id: str,
        user_id: str,
        events: Any = None,
        rpc_timeout_sec: float = DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
        lang: str = "en",
        device_name: str = "",
    ) -> None:
        self.sid = sid
        self.device_id = device_id or ""
        self.device_name = device_name or ""
        self.chat_id = chat_id
        self.user_id = user_id
        self.events = events
        self.rpc_timeout_sec = float(rpc_timeout_sec or DESKTOP_RPC_DEFAULT_TIMEOUT_SEC)
        self.lang = lang or (
            echo_i18n.resolve_backend_lang(user_id=user_id)
            if echo_i18n is not None
            else "en"
        )
        self.current_mode: str = DESKTOP_MODE_LOCAL_ONLY
        self._clipboard_enabled: bool = False
        self.monitors: List[Dict[str, Any]] = []
        self.monitor_id: int = 0
        self._last_was_inspect: bool = False
        self.abort_reason: Optional[str] = None
        self.last_abort_reason: Optional[str] = None
        self._last_screen_hash: Optional[str] = None
        self._unchanged_streak: int = 0

    @staticmethod
    def _hash_screen_b64(data: str) -> str:
        return hashlib.sha256(data.encode("ascii", errors="ignore")).hexdigest()

    def _status_text(self, key: str, fallback: str, **kwargs: Any) -> str:
        if echo_i18n is not None:
            txt = echo_i18n.t(key, self.lang, **kwargs)
            if txt and txt != key:
                return txt
        return fallback

    def _sync_live_snapshot(self) -> Optional[Dict[str, Any]]:
        if not self.device_id:
            return None
        snap = get_desktop_hub().get_live_snapshot(self.user_id, self.device_id)
        if isinstance(snap, dict):
            if snap.get("mode"):
                self.current_mode = normalize_desktop_mode(snap["mode"])
            if "clipboard_enabled" in snap:
                self._clipboard_enabled = bool(snap["clipboard_enabled"])
            if isinstance(snap.get("monitors"), list):
                self.monitors = list(snap["monitors"])
            if snap.get("monitor_id") is not None:
                try:
                    self.monitor_id = int(snap["monitor_id"])
                except (TypeError, ValueError):
                    pass
        return snap

    def get_tool_declarations(self) -> List[dict]:
        """Retourne les schémas Gemini dynamiquement selon le mode temps réel du PC."""
        snap = self._sync_live_snapshot()
        mode = normalize_desktop_mode(
            snap.get("mode") if isinstance(snap, dict) else self.current_mode
        )
        clipboard_enabled = (
            bool(snap.get("clipboard_enabled", self._clipboard_enabled))
            if isinstance(snap, dict)
            else self._clipboard_enabled
        )
        if mode in DESKTOP_AI_CONTROL_MODES:
            tools = list(DESKTOP_OBSERVE_TOOLS_SCHEMA)
            for schema in DESKTOP_CONTROL_TOOLS_SCHEMA:
                if not clipboard_enabled and schema.get("name") in (
                    "desktop_clipboard_write",
                    "desktop_clipboard_read",
                ):
                    continue
                tools.append(schema)
            return tools
        if mode in DESKTOP_AI_OBSERVE_MODES:
            return list(DESKTOP_OBSERVE_TOOLS_SCHEMA)
        return []

    def get_thinking_override(
        self, is_slice_exhausted: bool, last_fn_name: str
    ) -> Optional[str]:
        """Adapte le niveau de réflexion entre inspection visuelle et action motrice."""
        if is_slice_exhausted or self._last_was_inspect:
            return ECHO_DESKTOP_INSPECT_THINKING_LEVEL
        return ECHO_DESKTOP_ACT_THINKING_LEVEL

    def get_telemetry_metadata(self) -> dict:
        """Retourne les métadonnées de télémétrie courantes du poste distant."""
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "mode": self.current_mode,
            "monitor_id": self.monitor_id,
        }

    async def ensure_engine_ready(self, open_tab: bool = False) -> Dict[str, Any]:
        """Vérifie la disponibilité en ligne/observation IA du PC et capture l'écran initial."""
        dev, err_code, err_msg = resolve_target_desktop(
            self.user_id,
            self.device_id or None,
            require_online=True,
            require_ai_observe=True,
            chat_id=self.chat_id,
        )
        if err_code or not dev:
            return {
                "ok": False,
                "error_code": err_code or "desktop_unavailable",
                "message": err_msg or "PC distant indisponible.",
            }

        self.device_id = str(dev.get("device_id") or "")
        self.device_name = str(dev.get("name") or self.device_id)
        self.current_mode = normalize_desktop_mode(dev.get("mode"))
        self._clipboard_enabled = bool(dev.get("clipboard_enabled", False))
        self.monitors = list(dev.get("monitors") or [])
        self.monitor_id = int(dev.get("monitor_id") or 0)

        if open_tab:
            try:
                await open_desktop_ui_tab(
                    self.user_id,
                    self.chat_id,
                    self.device_id,
                    self.device_name,
                    events=self.events,
                )
            except Exception as exc:
                logger.debug(f"[DesktopLib] open_desktop_ui_tab ignore: {exc}")

        if self.events:
            dev_lbl = self.device_name or self.device_id or self.sid
            await self.events.status(
                self._status_text(
                    "echo.lib.desktop.capturing_screen",
                    f"🖥️ [{dev_lbl}] Capture d'écran du bureau...",
                    device_name=dev_lbl,
                ),
                done=False,
            )

        hub = get_desktop_hub()
        try:
            shot_res = await hub.send_rpc(
                self.user_id,
                self.device_id,
                "screenshot",
                {},
                timeout_sec=self.rpc_timeout_sec,
                chat_id=self.chat_id,
            )
        except DesktopAccessDeniedError as exc:
            return {"ok": False, "error_code": exc.error_code, "message": str(exc)}
        except DesktopOfflineError as exc:
            return {"ok": False, "error_code": exc.error_code, "message": str(exc)}
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "error_code": "desktop_timeout",
                "message": "Délai dépassé lors de la capture initiale du bureau.",
            }
        except Exception as exc:
            return {"ok": False, "error_code": "desktop_rpc_error", "message": str(exc)}

        if not isinstance(shot_res, dict) or not shot_res.get("ok"):
            err_c = (
                shot_res.get("error_code") if isinstance(shot_res, dict) else None
            ) or "desktop_screenshot_failed"
            err_m = (
                (shot_res.get("error") or shot_res.get("message"))
                if isinstance(shot_res, dict)
                else None
            ) or "Échec de la capture d'écran initiale."
            return {"ok": False, "error_code": str(err_c), "message": str(err_m)}

        self._sync_live_snapshot()
        if isinstance(shot_res, dict) and shot_res.get("image_base64"):
            self._last_screen_hash = self._hash_screen_b64(str(shot_res["image_base64"]))
            self._unchanged_streak = 0
        return {"ok": True, "device": dev, "initial_screenshot": shot_res}

    async def on_before_slice(self) -> None:
        self._sync_live_snapshot()

    async def on_after_slice(self, final_status: str) -> None:
        return None

    async def on_cleanup(self) -> None:
        return None

    @staticmethod
    def _validate_region(raw_region: Any) -> List[int]:
        if not isinstance(raw_region, (list, tuple)) or len(raw_region) != 4:
            raise ValueError("region doit être une liste [x1, y1, x2, y2] dans [0, 1000].")
        try:
            x1, y1, x2, y2 = (int(v) for v in raw_region)
        except (TypeError, ValueError) as exc:
            raise ValueError("Les bornes de region doivent être des entiers.") from exc
        if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            raise ValueError(
                "region invalide : requis 0 <= x1 < x2 <= 1000 et 0 <= y1 < y2 <= 1000."
            )
        return [x1, y1, x2, y2]

    @staticmethod
    def _parse_observe_args(
        fn_args: Dict[str, Any],
    ) -> Tuple[str, float, float, bool, Optional[str]]:
        query = str(fn_args.get("query") or "").strip()
        include_audio = bool(
            True if fn_args.get("include_audio") is None else fn_args.get("include_audio")
        )
        eff_dur, eff_fps = _clamp_observe_duration_and_fps(
            duration_sec=fn_args.get("duration_sec"),
            fps=fn_args.get("fps"),
            include_audio=include_audio,
            default_duration=DESKTOP_OBSERVE_DEFAULT_DURATION_SEC,
        )
        raw_mon = fn_args.get("monitor_id")
        mon_id = str(raw_mon).strip() if raw_mon is not None and str(raw_mon).strip() else None
        return query, eff_dur, eff_fps, include_audio, mon_id

    def _apply_mode_abort(self, err_code: str) -> Optional[str]:
        if err_code in ("desktop_local_only", "desktop_private"):
            self.current_mode = DESKTOP_MODE_LOCAL_ONLY
            return err_code
        if err_code == "desktop_remote_console":
            self.current_mode = DESKTOP_MODE_REMOTE_CONSOLE
            return "desktop_remote_console"
        if err_code == "desktop_user_view":
            self.current_mode = DESKTOP_MODE_USER_VIEW
            return "desktop_user_view"
        if err_code == "desktop_bound_to_other_chat":
            return "desktop_bound_to_other_chat"
        if err_code == "desktop_offline":
            return "desktop_offline"
        if err_code == "desktop_session_locked":
            return "desktop_session_locked"
        return None

    def _map_desktop_error_message(self, err_code: str, fallback: str) -> str:
        if err_code == "desktop_uipi_blocked":
            return self._status_text(
                "echo.be.desktop.uipi_blocked",
                "Action bloquée par Windows (UIPI) : la fenêtre cible dispose de privilèges élevés (administrateur, ex. Gestionnaire des tâches ou UAC) et ne peut pas être pilotée à distance. Cesser les tentatives sur cette fenêtre et informer l'Orchestrateur.",
            )
        if err_code == "desktop_session_locked":
            return self._status_text(
                "echo.be.desktop.session_locked",
                "Action refusée : la session Windows du PC distant est verrouillée. Un déverrouillage physique est requis.",
            )
        if err_code == "desktop_clipboard_disabled":
            return self._status_text(
                "echo.be.desktop.clipboard_disabled",
                "Action refusée : le partage du presse-papiers est désactivé sur ce poste (switch Clipboard sur OFF).",
            )
        if err_code == "desktop_remote_console":
            return self._status_text(
                "echo.be.desktop.remote_console_mode",
                "Action refusée : le PC distant est en mode Remote Console (accès visuel et pilotage Bureau désactivés).",
            )
        return fallback

    def _build_rpc_params(self, fn_name: str, fn_args: Dict[str, Any]) -> Tuple[Dict[str, Any], float]:
        rpc_params: Dict[str, Any] = {}
        call_timeout = self.rpc_timeout_sec

        if fn_name == "desktop_screenshot":
            if fn_args.get("region") is not None:
                rpc_params["region"] = self._validate_region(fn_args["region"])
            if fn_args.get("monitor_id") is not None:
                rpc_params["monitor_id"] = int(fn_args["monitor_id"])
        elif fn_name == "desktop_select_monitor":
            if fn_args.get("monitor_id") is None:
                raise ValueError("monitor_id est requis pour desktop_select_monitor.")
            rpc_params["monitor_id"] = int(fn_args["monitor_id"])
        elif fn_name == "desktop_wait":
            raw_ms = fn_args.get("ms", 500)
            try:
                ms = int(500 if raw_ms is None else raw_ms)
            except (TypeError, ValueError):
                ms = 500
            rpc_params["ms"] = max(0, min(DESKTOP_WAIT_MAX_MS, ms))
        elif fn_name == "desktop_drag":
            for coord in ("x1", "y1", "x2", "y2"):
                if fn_args.get(coord) is None:
                    raise ValueError(f"{coord} est requis pour desktop_drag.")
                rpc_params[coord] = fn_args[coord]
            if fn_args.get("button") is not None:
                rpc_params["button"] = fn_args["button"]
        elif fn_name == "desktop_press_key":
            if fn_args.get("combo") is not None:
                rpc_params["combo"] = fn_args["combo"]
            if fn_args.get("repeat") is not None:
                try:
                    rep = int(fn_args["repeat"])
                except (TypeError, ValueError):
                    rep = 1
                rpc_params["repeat"] = max(1, min(50, rep))
        else:
            for key, val in fn_args.items():
                if key == "return_screenshot":
                    continue
                if val is not None:
                    rpc_params[key] = val

        return rpc_params, call_timeout

    async def execute_tool_calls(
        self,
        tool_calls: List[dict],
        remaining_slice_calls: int,
        current_model_key: str,
        history: List[dict],
    ) -> tuple[List[dict], int, int, Optional[str], str]:
        """Exécute séquentiellement les appels d'outils Desktop dans la limite du tour."""
        allowed_calls = tool_calls[:ECHO_MAX_PARALLEL_TOOLS_PER_TURN]
        excess_calls = tool_calls[ECHO_MAX_PARALLEL_TOOLS_PER_TURN:]

        slot_results: List[Optional[dict]] = [None] * len(allowed_calls)
        pending_inline_parts: List[dict] = []
        err_streak = 0
        abort_reason: Optional[str] = None
        self.abort_reason = None
        self.last_abort_reason = None
        last_fn_name = "desktop_screenshot"
        last_succeeded_fn = ""
        requested_post_screenshot = False
        has_effect_action = False
        mutating_slot_indices: List[int] = []
        self._last_was_inspect = False

        hub = get_desktop_hub()
        dev_lbl = self.device_name or self.device_id or self.sid

        observe_indices = [
            idx
            for idx, fc in enumerate(allowed_calls)
            if str(fc.get("name") or "") == "desktop_observe"
        ]
        has_mutating_in_turn = any(
            _TOOL_TO_RPC_ACTION.get(str(fc.get("name") or "")) in DESKTOP_MUTATING_ACTIONS
            for fc in allowed_calls
        )
        coupled_observe = bool(observe_indices and has_mutating_in_turn)
        recording_started = False
        coupled_fps = ECHO_VIDEO_DEFAULT_FPS
        coupled_dur = DESKTOP_OBSERVE_DEFAULT_DURATION_SEC
        coupled_audio = True
        coupled_mon: Optional[str] = None

        if coupled_observe:
            last_obs_args = dict(allowed_calls[observe_indices[-1]].get("args") or {})
            _, coupled_dur, coupled_fps, coupled_audio, coupled_mon = self._parse_observe_args(
                last_obs_args
            )
            start_params: Dict[str, Any] = {
                "fps": coupled_fps,
                "include_audio": coupled_audio,
                "max_duration_sec": DESKTOP_OBSERVE_MAX_DURATION_SEC,
            }
            if coupled_mon is not None:
                try:
                    start_params["monitor_id"] = int(coupled_mon)
                except (TypeError, ValueError):
                    start_params["monitor_id"] = coupled_mon
            if self.events:
                await self.events.status(
                    self._status_text(
                        "echo.lib.desktop.observing_clip",
                        f"🎬 [{dev_lbl}] Enregistrement d'observation ({coupled_fps:g} fps)...",
                        device_name=dev_lbl,
                    ),
                    done=False,
                )
            try:
                rec_start_res = await hub.send_rpc(
                    self.user_id,
                    self.device_id,
                    "record_start",
                    start_params,
                    timeout_sec=max(self.rpc_timeout_sec, 30.0),
                    chat_id=self.chat_id,
                )
                self._sync_live_snapshot()
                if isinstance(rec_start_res, dict) and rec_start_res.get("ok"):
                    recording_started = True
                else:
                    err_c = str(
                        (rec_start_res.get("error_code") if isinstance(rec_start_res, dict) else None)
                        or ""
                    )
                    abort_reason = self._apply_mode_abort(err_c)
            except DesktopAccessDeniedError as exc:
                abort_reason = self._apply_mode_abort(exc.error_code)
            except DesktopOfflineError:
                abort_reason = "desktop_offline"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug(f"[DesktopLib] record_start ignore: {exc}")

        try:
            for idx, fc in enumerate(allowed_calls):
                fn_name = str(fc.get("name") or "")
                fn_args = dict(fc.get("args") or {})
                fn_id = fc.get("id")
                if fn_name:
                    last_fn_name = fn_name

                if abort_reason is not None:
                    _abort_fr: dict = {
                        "name": fn_name,
                        "response": {
                            "status": "aborted",
                            "error_code": abort_reason,
                            "message": f"Appel annulé suite à l'arrêt ({abort_reason}).",
                        },
                    }
                    if fn_id:
                        _abort_fr["id"] = fn_id
                    slot_results[idx] = {"functionResponse": _abort_fr}
                    continue

                if fn_name == "desktop_observe" and coupled_observe:
                    self._last_was_inspect = True
                    continue

                action = _TOOL_TO_RPC_ACTION.get(fn_name)
                if not action:
                    err_streak += 1
                    _unk_fr: dict = {
                        "name": fn_name,
                        "response": {
                            "status": "error",
                            "error_code": "unknown_tool",
                            "message": f"Outil Desktop inconnu : {fn_name}",
                        },
                    }
                    if fn_id:
                        _unk_fr["id"] = fn_id
                    slot_results[idx] = {"functionResponse": _unk_fr}
                    continue

                is_inspect = fn_name in (
                    "desktop_screenshot",
                    "desktop_list_monitors",
                    "desktop_select_monitor",
                    "desktop_observe",
                )
                if is_inspect:
                    self._last_was_inspect = True

                if self.events:
                    if fn_name == "desktop_screenshot":
                        st_msg = self._status_text(
                            "echo.lib.desktop.capturing_screen",
                            f"🖥️ [{dev_lbl}] Capture d'écran...",
                            device_name=dev_lbl,
                        )
                    elif fn_name == "desktop_observe":
                        _, est_dur, est_fps, _, _ = self._parse_observe_args(fn_args)
                        st_msg = self._status_text(
                            "echo.lib.desktop.observing_clip",
                            f"🎬 [{dev_lbl}] Observation audiovisuelle ({est_dur:g}s @ {est_fps:g} fps)...",
                            duration_sec=est_dur,
                            device_name=dev_lbl,
                        )
                    else:
                        st_msg = self._status_text(
                            "echo.lib.desktop.executing_action",
                            f"🖱️ [{dev_lbl}] {fn_name}",
                            action=fn_name,
                            device_name=dev_lbl,
                        )
                    await self.events.status(st_msg, done=False)

                _resp: Dict[str, Any] = {}
                try:
                    if fn_name == "desktop_observe":
                        obs_q, obs_dur, obs_fps, obs_audio, obs_mon = self._parse_observe_args(fn_args)
                        if not obs_q:
                            raise ValueError("query est requis pour desktop_observe.")
                        obs_res = await observe_desktop_clip(
                            user_id=self.user_id,
                            device_id=self.device_id,
                            query=obs_q,
                            duration_sec=obs_dur,
                            fps=obs_fps,
                            include_audio=obs_audio,
                            monitor_id=obs_mon,
                            model_id=current_model_key or "MODEL_APOLLO",
                            chat_id=self.chat_id,
                            lang=self.lang,
                            hub=hub,
                        )
                        self._sync_live_snapshot()
                        if not isinstance(obs_res, dict) or not obs_res.get("ok"):
                            err_c = str(
                                (obs_res.get("error_code") if isinstance(obs_res, dict) else None)
                                or "desktop_observe_failed"
                            )
                            err_m = str(
                                (obs_res.get("error") if isinstance(obs_res, dict) else None)
                                or "Échec de l'observation audiovisuelle."
                            )
                            err_streak += 1
                            abort_reason = self._apply_mode_abort(err_c)
                            _resp = {
                                "status": "error",
                                "error_code": err_c,
                                "message": err_m,
                            }
                        else:
                            err_streak = 0
                            last_succeeded_fn = fn_name
                            _resp = {
                                "status": "success",
                                "analysis": obs_res["analysis"],
                                "duration_sec": obs_res["duration_sec"],
                                "fps": obs_res["fps"],
                                "audio_included": obs_res["audio_included"],
                                "size_bytes": obs_res["size_bytes"],
                                "truncated_by_size": obs_res["truncated_by_size"],
                            }
                    elif fn_name == "desktop_type_text" and _is_forbidden_key_text(str(fn_args.get("text") or "")):
                        err_streak += 1
                        _resp = {
                            "status": "error",
                            "error_code": "use_press_key",
                            "message": (
                                "Notation caret ou séquence ANSI interdite dans desktop_type_text : "
                                "utiliser desktop_press_key (ex: '^C' → 'ctrl+c', '^M' → 'enter', "
                                "'^[' → 'esc', flèches → 'left'/'right'/'up'/'down', Début/Fin → 'home'/'end')."
                            ),
                        }
                    else:
                        rpc_params, call_timeout = self._build_rpc_params(fn_name, fn_args)
                        res = await hub.send_rpc(
                            self.user_id,
                            self.device_id,
                            action,
                            rpc_params,
                            timeout_sec=call_timeout,
                            chat_id=self.chat_id,
                        )
                        self._sync_live_snapshot()
                        if not isinstance(res, dict) or not res.get("ok"):
                            err_c = str(
                                (res.get("error_code") if isinstance(res, dict) else None)
                                or "desktop_rpc_failed"
                            )
                            raw_err_m = str(
                                (
                                    (res.get("error") or res.get("message"))
                                    if isinstance(res, dict)
                                    else None
                                )
                                or "Échec de l'opération Desktop."
                            )
                            err_m = self._map_desktop_error_message(err_c, raw_err_m)
                            err_streak += 1
                            abort_reason = self._apply_mode_abort(err_c)
                            _resp = {
                                "status": "error",
                                "error_code": err_c,
                                "message": err_m,
                            }
                        else:
                            err_streak = 0
                            last_succeeded_fn = fn_name
                            if fn_name in _RETURN_SCREENSHOT_ELIGIBLE_TOOLS and bool(
                                fn_args.get("return_screenshot", False)
                            ):
                                requested_post_screenshot = True

                            _is_injected = action in _DESKTOP_INJECTED_STATUS_ACTIONS
                            _resp = {"status": "injected" if _is_injected else "success"}
                            if _is_injected:
                                mutating_slot_indices.append(idx)
                            if action in _DESKTOP_EFFECT_CHECK_ACTIONS:
                                has_effect_action = True
                            for k, v in res.items():
                                if k in ("ok", "type", "req_id", "image_base64", "audio_base64", "video_bytes"):
                                    continue
                                _resp[k] = v

                            if res.get("image_base64"):
                                if fn_name == "desktop_screenshot" and fn_args.get("region") is None:
                                    self._last_screen_hash = self._hash_screen_b64(str(res["image_base64"]))
                                    self._unchanged_streak = 0
                                mime = str(res.get("mime_type") or "image/jpeg")
                                pending_inline_parts.append({
                                    "inlineData": {
                                        "mimeType": mime,
                                        "data": res["image_base64"],
                                    }
                                })
                                _resp.setdefault(
                                    "message",
                                    "Capture d'écran jointe au format multimodal.",
                                )
                except DesktopAccessDeniedError as exc:
                    err_streak += 1
                    abort_reason = self._apply_mode_abort(exc.error_code)
                    _resp = {
                        "status": "error",
                        "error_code": exc.error_code,
                        "message": self._map_desktop_error_message(exc.error_code, str(exc)),
                    }
                except DesktopOfflineError as exc:
                    err_streak += 1
                    abort_reason = "desktop_offline"
                    _resp = {
                        "status": "error",
                        "error_code": exc.error_code or "desktop_offline",
                        "message": str(exc),
                    }
                except (DesktopInvalidMonitorError, ValueError) as exc:
                    err_streak += 1
                    _resp = {
                        "status": "error",
                        "error_code": getattr(exc, "error_code", "invalid_argument"),
                        "message": str(exc),
                    }
                except asyncio.TimeoutError:
                    err_streak += 1
                    _resp = {
                        "status": "error",
                        "error_code": "desktop_timeout",
                        "message": f"Délai dépassé lors de l'exécution de {fn_name}.",
                    }
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    err_streak += 1
                    _resp = {
                        "status": "error",
                        "error_code": "desktop_rpc_error",
                        "message": str(exc),
                    }

                _fr: dict = {"name": fn_name, "response": _resp}
                if fn_id:
                    _fr["id"] = fn_id
                slot_results[idx] = {"functionResponse": _fr}

            if coupled_observe:
                if recording_started and abort_reason is None:
                    stop_res: Optional[Dict[str, Any]] = None
                    clip_bytes: Optional[bytes] = None
                    try:
                        if self.events:
                            await self.events.status(
                                self._status_text(
                                    "echo.lib.desktop.observing_clip",
                                    f"🎞️ [{dev_lbl}] Analyse du clip d'observation...",
                                    device_name=dev_lbl,
                                ),
                                done=False,
                            )
                        recording_started = False
                        stop_res = await hub.send_rpc(
                            self.user_id,
                            self.device_id,
                            "record_stop",
                            {"fps": coupled_fps, "tail_wait_sec": coupled_dur},
                            timeout_sec=max(self.rpc_timeout_sec, coupled_dur + 25.0),
                            chat_id=self.chat_id,
                        )
                        self._sync_live_snapshot()
                        if isinstance(stop_res, dict) and stop_res.get("ok") and stop_res.get("video_bytes"):
                            clip_bytes = stop_res["video_bytes"]
                            for obs_idx in observe_indices:
                                obs_fc = allowed_calls[obs_idx]
                                obs_id = obs_fc.get("id")
                                obs_q, obs_d, obs_f, obs_a, obs_m = self._parse_observe_args(
                                    dict(obs_fc.get("args") or {})
                                )
                                if not obs_q:
                                    err_streak += 1
                                    obs_resp: Dict[str, Any] = {
                                        "status": "error",
                                        "error_code": "invalid_argument",
                                        "message": "query est requis pour desktop_observe.",
                                    }
                                else:
                                    obs_res = await observe_desktop_clip(
                                        user_id=self.user_id,
                                        device_id=self.device_id,
                                        query=obs_q,
                                        duration_sec=obs_d,
                                        fps=obs_f,
                                        include_audio=obs_a,
                                        monitor_id=obs_m,
                                        video_bytes=clip_bytes,
                                        clip_meta=stop_res,
                                        model_id=current_model_key or "MODEL_APOLLO",
                                        chat_id=self.chat_id,
                                        lang=self.lang,
                                        hub=hub,
                                    )
                                    if isinstance(obs_res, dict) and obs_res.get("ok"):
                                        err_streak = 0
                                        last_succeeded_fn = "desktop_observe"
                                        obs_resp = {
                                            "status": "success",
                                            "analysis": obs_res["analysis"],
                                            "duration_sec": obs_res["duration_sec"],
                                            "fps": obs_res["fps"],
                                            "audio_included": obs_res["audio_included"],
                                            "size_bytes": obs_res["size_bytes"],
                                            "truncated_by_size": obs_res["truncated_by_size"],
                                        }
                                    else:
                                        err_c = str(
                                            (obs_res.get("error_code") if isinstance(obs_res, dict) else None)
                                            or "desktop_observe_failed"
                                        )
                                        err_m = str(
                                            (obs_res.get("error") if isinstance(obs_res, dict) else None)
                                            or "Échec de l'observation audiovisuelle."
                                        )
                                        err_streak += 1
                                        obs_resp = {
                                            "status": "error",
                                            "error_code": err_c,
                                            "message": err_m,
                                        }
                                _ofr: dict = {"name": "desktop_observe", "response": obs_resp}
                                if obs_id:
                                    _ofr["id"] = obs_id
                                slot_results[obs_idx] = {"functionResponse": _ofr}
                        else:
                            err_c = str(
                                (stop_res.get("error_code") if isinstance(stop_res, dict) else None)
                                or "desktop_observe_failed"
                            )
                            err_m = str(
                                ((stop_res.get("error") or stop_res.get("message")) if isinstance(stop_res, dict) else None)
                                or "Échec lors de l'arrêt de l'enregistrement d'observation."
                            )
                            err_streak += 1
                            abort_reason = self._apply_mode_abort(err_c) or abort_reason
                            for obs_idx in observe_indices:
                                obs_fc = allowed_calls[obs_idx]
                                obs_id = obs_fc.get("id")
                                _ofr = {
                                    "name": "desktop_observe",
                                    "response": {"status": "error", "error_code": err_c, "message": err_m},
                                }
                                if obs_id:
                                    _ofr["id"] = obs_id
                                slot_results[obs_idx] = {"functionResponse": _ofr}
                    except DesktopAccessDeniedError as exc:
                        err_streak += 1
                        abort_reason = self._apply_mode_abort(exc.error_code)
                        for obs_idx in observe_indices:
                            obs_id = allowed_calls[obs_idx].get("id")
                            _ofr = {
                                "name": "desktop_observe",
                                "response": {"status": "error", "error_code": exc.error_code, "message": str(exc)},
                            }
                            if obs_id:
                                _ofr["id"] = obs_id
                            slot_results[obs_idx] = {"functionResponse": _ofr}
                    except DesktopOfflineError as exc:
                        err_streak += 1
                        abort_reason = "desktop_offline"
                        for obs_idx in observe_indices:
                            obs_id = allowed_calls[obs_idx].get("id")
                            _ofr = {
                                "name": "desktop_observe",
                                "response": {
                                    "status": "error",
                                    "error_code": exc.error_code or "desktop_offline",
                                    "message": str(exc),
                                },
                            }
                            if obs_id:
                                _ofr["id"] = obs_id
                            slot_results[obs_idx] = {"functionResponse": _ofr}
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        err_streak += 1
                        for obs_idx in observe_indices:
                            obs_id = allowed_calls[obs_idx].get("id")
                            _ofr = {
                                "name": "desktop_observe",
                                "response": {"status": "error", "error_code": "desktop_rpc_error", "message": str(exc)},
                            }
                            if obs_id:
                                _ofr["id"] = obs_id
                            slot_results[obs_idx] = {"functionResponse": _ofr}
                    finally:
                        clip_bytes = None
                        if isinstance(stop_res, dict):
                            stop_res.pop("video_bytes", None)
                else:
                    # record_start non actif ou abort_reason déjà levé
                    for obs_idx in observe_indices:
                        if slot_results[obs_idx] is not None:
                            continue
                        obs_fc = allowed_calls[obs_idx]
                        obs_id = obs_fc.get("id")
                        if abort_reason is not None:
                            _ofr = {
                                "name": "desktop_observe",
                                "response": {
                                    "status": "aborted",
                                    "error_code": abort_reason,
                                    "message": f"Appel annulé suite à l'arrêt ({abort_reason}).",
                                },
                            }
                            if obs_id:
                                _ofr["id"] = obs_id
                            slot_results[obs_idx] = {"functionResponse": _ofr}
                        else:
                            obs_q, obs_d, obs_f, obs_a, obs_m = self._parse_observe_args(
                                dict(obs_fc.get("args") or {})
                            )
                            obs_res = await observe_desktop_clip(
                                user_id=self.user_id,
                                device_id=self.device_id,
                                query=obs_q,
                                duration_sec=obs_d,
                                fps=obs_f,
                                include_audio=obs_a,
                                monitor_id=obs_m,
                                model_id=current_model_key or "MODEL_APOLLO",
                                chat_id=self.chat_id,
                                lang=self.lang,
                                hub=hub,
                            )
                            if isinstance(obs_res, dict) and obs_res.get("ok"):
                                err_streak = 0
                                last_succeeded_fn = "desktop_observe"
                                obs_resp = {
                                    "status": "success",
                                    "analysis": obs_res["analysis"],
                                    "duration_sec": obs_res["duration_sec"],
                                    "fps": obs_res["fps"],
                                    "audio_included": obs_res["audio_included"],
                                    "size_bytes": obs_res["size_bytes"],
                                    "truncated_by_size": obs_res["truncated_by_size"],
                                }
                            else:
                                err_c = str(
                                    (obs_res.get("error_code") if isinstance(obs_res, dict) else None)
                                    or "desktop_observe_failed"
                                )
                                err_m = str(
                                    (obs_res.get("error") if isinstance(obs_res, dict) else None)
                                    or "Échec de l'observation audiovisuelle."
                                )
                                err_streak += 1
                                abort_reason = self._apply_mode_abort(err_c) or abort_reason
                                obs_resp = {"status": "error", "error_code": err_c, "message": err_m}
                            _ofr = {"name": "desktop_observe", "response": obs_resp}
                            if obs_id:
                                _ofr["id"] = obs_id
                            slot_results[obs_idx] = {"functionResponse": _ofr}
        finally:
            if recording_started:
                cleanup_res: Optional[Dict[str, Any]] = None
                try:
                    cleanup_res = await hub.send_rpc(
                        self.user_id,
                        self.device_id,
                        "record_stop",
                        {"fps": coupled_fps, "tail_wait_sec": 0.0},
                        timeout_sec=10.0,
                        chat_id=self.chat_id,
                    )
                except Exception:
                    pass
                finally:
                    if isinstance(cleanup_res, dict):
                        cleanup_res.pop("video_bytes", None)

        response_parts: List[dict] = [item for item in slot_results if item is not None]

        for fc in excess_calls:
            fn_id = fc.get("id")
            _efr: dict = {
                "name": fc.get("name", "unknown"),
                "response": {
                    "status": "exceeded_parallel_per_turn_limit",
                    "message": (
                        f"Limite par tour atteinte ({ECHO_MAX_PARALLEL_TOOLS_PER_TURN} appels max). "
                        "Réémettre au tour suivant si nécessaire."
                    ),
                },
            }
            if fn_id:
                _efr["id"] = fn_id
            response_parts.append({"functionResponse": _efr})

        if (
            requested_post_screenshot
            and last_succeeded_fn != "desktop_screenshot"
            and abort_reason is None
        ):
            try:
                if self.events:
                    await self.events.status(
                        self._status_text(
                            "echo.lib.desktop.capturing_screen",
                            f"🖥️ [{dev_lbl}] Capture d'écran post-action...",
                            device_name=dev_lbl,
                        ),
                        done=False,
                    )
                post_res = await hub.send_rpc(
                    self.user_id,
                    self.device_id,
                    "screenshot",
                    {},
                    timeout_sec=self.rpc_timeout_sec,
                    chat_id=self.chat_id,
                )
                self._sync_live_snapshot()
                if (
                    isinstance(post_res, dict)
                    and post_res.get("ok")
                    and post_res.get("image_base64")
                ):
                    self._last_was_inspect = True
                    new_hash = self._hash_screen_b64(str(post_res["image_base64"]))
                    screen_changed = (self._last_screen_hash is None) or (new_hash != self._last_screen_hash)
                    self._last_screen_hash = new_hash
                    for m_idx in mutating_slot_indices:
                        slot_item = slot_results[m_idx]
                        if isinstance(slot_item, dict) and "functionResponse" in slot_item:
                            slot_item["functionResponse"]["response"]["screen_changed"] = screen_changed
                    if has_effect_action:
                        if screen_changed:
                            self._unchanged_streak = 0
                        else:
                            self._unchanged_streak += 1
                            if mutating_slot_indices:
                                m_idx = mutating_slot_indices[-1]
                                slot_item = slot_results[m_idx]
                                if isinstance(slot_item, dict) and "functionResponse" in slot_item:
                                    resp_dict = slot_item["functionResponse"]["response"]
                                    resp_dict["warning"] = (
                                        "Aucun changement visuel détecté sur l'écran après l'action "
                                        "(screen_changed=False). L'action a probablement été ignorée, "
                                        "mal ciblée ou bloquée."
                                    )
                                    if self._unchanged_streak >= _DESKTOP_UNCHANGED_ERR_THRESHOLD:
                                        resp_dict["unchanged_streak"] = self._unchanged_streak
                                        if err_streak == 0:
                                            err_streak = len(allowed_calls)
                    pending_inline_parts.append({
                        "inlineData": {
                            "mimeType": str(post_res.get("mime_type") or "image/jpeg"),
                            "data": post_res["image_base64"],
                        }
                    })
                elif isinstance(post_res, dict):
                    post_err = str(post_res.get("error_code") or "")
                    mapped_abort = self._apply_mode_abort(post_err)
                    if mapped_abort is not None:
                        abort_reason = mapped_abort
            except DesktopAccessDeniedError as exc:
                mapped_abort = self._apply_mode_abort(exc.error_code)
                if mapped_abort is not None:
                    abort_reason = mapped_abort
            except DesktopOfflineError:
                abort_reason = "desktop_offline"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug(f"[DesktopLib] Capture post-action ignoree: {exc}")

        if pending_inline_parts:
            response_parts.extend(pending_inline_parts)

        prune_desktop_heavy_context(history)
        self.abort_reason = abort_reason
        self.last_abort_reason = abort_reason
        return (
            response_parts,
            len(allowed_calls),
            err_streak,
            None,
            last_fn_name,
        )
