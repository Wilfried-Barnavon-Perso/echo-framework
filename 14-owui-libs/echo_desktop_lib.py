# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Desktop Lib
author: ECHO Framework
version: 6.38.2.1
description: Composant système interne : ECHO Desktop Lib (observateur & pilote Bureau Distant B2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.38.2.1: Création de echo_desktop_lib (résolution PC, schémas Gemini, élagage et DesktopToolDispatcher).

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

import orjson

from echo_constants import (
    DESKTOP_CAPTURE_AUDIO_MAX_SEC,
    DESKTOP_MODE_CONTROL,
    DESKTOP_MODE_PRIVATE,
    DESKTOP_MUTATING_ACTIONS,
    DESKTOP_PRUNE_KEEP_TAIL_MESSAGES,
    DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
    DESKTOP_WAIT_MAX_MS,
    ECHO_DESKTOP_ACT_THINKING_LEVEL,
    ECHO_DESKTOP_INSPECT_THINKING_LEVEL,
    ECHO_MAX_PARALLEL_TOOLS_PER_TURN,
)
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
    {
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
    },
    {
        "name": "desktop_capture_audio",
        "description": (
            f"Capture un court extrait audio système du poste distant (borné [1, {DESKTOP_CAPTURE_AUDIO_MAX_SEC}]s)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "duration_sec": {
                    "type": "integer",
                    "description": f"Durée en secondes (défaut 5, borné [1, {DESKTOP_CAPTURE_AUDIO_MAX_SEC}]).",
                },
            },
        },
    },
]


DESKTOP_CONTROL_TOOLS_SCHEMA: List[dict] = [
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
        "description": "Saisit du texte au clavier dans le champ actif du poste distant.",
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
        "description": "Envoie une touche ou combinaison clavier (ex: 'enter', 'ctrl+c', 'alt+tab').",
        "parameters": {
            "type": "object",
            "properties": {
                "combo": {"type": "string", "description": "Touche ou combinaison de touches."},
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
]


_TOOL_TO_RPC_ACTION: Dict[str, str] = {
    "desktop_screenshot": "screenshot",
    "desktop_list_monitors": "list_monitors",
    "desktop_select_monitor": "select_monitor",
    "desktop_capture_audio": "capture_audio",
    "desktop_click": "click",
    "desktop_move": "move",
    "desktop_drag": "drag",
    "desktop_type_text": "type_text",
    "desktop_press_key": "press_key",
    "desktop_scroll": "scroll",
    "desktop_wait": "wait",
    "desktop_clipboard_write": "clipboard_write",
}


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
        mode = str(live.get("mode") or DESKTOP_MODE_PRIVATE) if online else DESKTOP_MODE_PRIVATE
        results.append({
            "device_id": dev_id,
            "name": str(dev.get("name") or ""),
            "os_info": str(dev.get("os_info") or ""),
            "agent_version": str(live.get("agent_version") or dev.get("agent_version") or ""),
            "online": online,
            "mode": mode,
            "monitor_id": int(live.get("monitor_id") or 0) if online else 0,
            "monitors": list(live.get("monitors") or []) if online else [],
            "active_encoder": str(live.get("active_encoder") or "") if online else "",
            "audio_active": bool(live.get("audio_active", False)) if online else False,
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


def _private_mode_instruction(device_label: str) -> str:
    return (
        f"Le PC distant « {device_label} » est en mode Privé. "
        "Activez le mode Observer (RO) ou Contrôler (RW) dans ECHO-UI ou via le Tray Windows."
    )


def resolve_target_desktop(
    user_id: str,
    device_id: Optional[str] = None,
    require_online: bool = True,
    require_non_private: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """Résout le PC distant cible selon device_id, statut en ligne et mode de confidentialité."""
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
            if require_non_private:
                non_priv = [
                    d for d in online_devs if d.get("mode") != DESKTOP_MODE_PRIVATE
                ]
                if len(online_devs) == 1:
                    if online_devs[0].get("mode") == DESKTOP_MODE_PRIVATE:
                        lbl = str(online_devs[0].get("name") or online_devs[0].get("device_id"))
                        return None, "desktop_private", _private_mode_instruction(lbl)
                    chosen = online_devs[0]
                elif len(non_priv) == 1:
                    chosen = non_priv[0]
                elif len(non_priv) > 1:
                    return (
                        None,
                        "desktop_ambiguous",
                        (
                            f"Plusieurs PC distants accessibles sont en ligne : "
                            f"{_format_desktop_list(non_priv)}. Précisez device_id."
                        ),
                    )
                else:
                    return (
                        None,
                        "desktop_private",
                        (
                            f"Tous les PC en ligne sont en mode Privé ({_format_desktop_list(online_devs)}). "
                            "Activez Observer (RO) ou Contrôler (RW) dans ECHO-UI ou le Tray Windows."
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
    if require_non_private and chosen.get("mode") == DESKTOP_MODE_PRIVATE:
        return None, "desktop_private", _private_mode_instruction(lbl)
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
    if not isinstance(history_list, list):
        return
    eff_tail = max(0, int(keep_tail))
    cutoff = len(history_list) - eff_tail
    if cutoff <= 0:
        return
    for idx in range(cutoff):
        msg = history_list[idx]
        if not isinstance(msg, dict):
            continue
        parts = msg.get("parts")
        if not isinstance(parts, list):
            continue
        if not any(isinstance(p, dict) and "inlineData" in p for p in parts):
            continue
        kept = [p for p in parts if not (isinstance(p, dict) and "inlineData" in p)]
        if not kept:
            kept = [{"text": "[Capture multimodale ancienne élaguée]"}]
        msg["parts"] = kept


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
    mode = dev.get("mode") or DESKTOP_MODE_PRIVATE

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
        self.current_mode: str = DESKTOP_MODE_PRIVATE
        self.monitors: List[Dict[str, Any]] = []
        self.monitor_id: int = 0
        self._last_was_inspect: bool = False
        self.abort_reason: Optional[str] = None
        self.last_abort_reason: Optional[str] = None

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
                self.current_mode = str(snap["mode"])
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
        mode = str(snap.get("mode") or self.current_mode) if isinstance(snap, dict) else self.current_mode
        if mode == DESKTOP_MODE_CONTROL:
            return list(DESKTOP_OBSERVE_TOOLS_SCHEMA) + list(DESKTOP_CONTROL_TOOLS_SCHEMA)
        return list(DESKTOP_OBSERVE_TOOLS_SCHEMA)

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
        """Vérifie la disponibilité en ligne/non-privée du PC et capture l'écran initial."""
        dev, err_code, err_msg = resolve_target_desktop(
            self.user_id,
            self.device_id or None,
            require_online=True,
            require_non_private=True,
        )
        if err_code or not dev:
            return {
                "ok": False,
                "error_code": err_code or "desktop_unavailable",
                "message": err_msg or "PC distant indisponible.",
            }

        self.device_id = str(dev.get("device_id") or "")
        self.device_name = str(dev.get("name") or self.device_id)
        self.current_mode = str(dev.get("mode") or DESKTOP_MODE_PRIVATE)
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

    def _build_rpc_params(self, fn_name: str, fn_args: Dict[str, Any]) -> Tuple[Dict[str, Any], float]:
        rpc_params: Dict[str, Any] = {}
        call_timeout = self.rpc_timeout_sec

        if fn_name == "desktop_screenshot":
            if fn_args.get("region") is not None:
                rpc_params["region"] = self._validate_region(fn_args["region"])
            if fn_args.get("monitor_id") is not None:
                rpc_params["monitor_id"] = int(fn_args["monitor_id"])
        elif fn_name == "desktop_capture_audio":
            raw_dur = fn_args.get("duration_sec", 5)
            try:
                dur = int(5 if raw_dur is None else raw_dur)
            except (TypeError, ValueError):
                dur = 5
            dur = max(1, min(DESKTOP_CAPTURE_AUDIO_MAX_SEC, dur))
            rpc_params["duration_sec"] = dur
            call_timeout = max(self.rpc_timeout_sec, float(dur) + 15.0)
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
        else:
            for key, val in fn_args.items():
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

        response_parts: List[dict] = []
        pending_inline_parts: List[dict] = []
        err_streak = 0
        abort_reason: Optional[str] = None
        self.abort_reason = None
        self.last_abort_reason = None
        last_fn_name = "desktop_screenshot"
        last_succeeded_fn = ""
        has_mutating_or_monitor_change = False
        self._last_was_inspect = False

        hub = get_desktop_hub()

        for fc in allowed_calls:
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
                response_parts.append({"functionResponse": _abort_fr})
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
                response_parts.append({"functionResponse": _unk_fr})
                continue

            is_inspect = fn_name in (
                "desktop_screenshot",
                "desktop_list_monitors",
                "desktop_select_monitor",
                "desktop_capture_audio",
            )
            if is_inspect:
                self._last_was_inspect = True

            if self.events:
                dev_lbl = self.device_name or self.device_id or self.sid
                if fn_name == "desktop_screenshot":
                    st_msg = self._status_text(
                        "echo.lib.desktop.capturing_screen",
                        f"🖥️ [{dev_lbl}] Capture d'écran...",
                        device_name=dev_lbl,
                    )
                elif fn_name == "desktop_capture_audio":
                    raw_d = fn_args.get("duration_sec", 5)
                    try:
                        est_dur = max(1, min(DESKTOP_CAPTURE_AUDIO_MAX_SEC, int(5 if raw_d is None else raw_d)))
                    except (TypeError, ValueError):
                        est_dur = 5
                    st_msg = self._status_text(
                        "echo.lib.desktop.capturing_audio",
                        f"🔊 [{dev_lbl}] Capture audio ({est_dur}s)...",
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
                rpc_params, call_timeout = self._build_rpc_params(fn_name, fn_args)
                res = await hub.send_rpc(
                    self.user_id,
                    self.device_id,
                    action,
                    rpc_params,
                    timeout_sec=call_timeout,
                )
                self._sync_live_snapshot()
                if not isinstance(res, dict) or not res.get("ok"):
                    err_c = str(
                        (res.get("error_code") if isinstance(res, dict) else None)
                        or "desktop_rpc_failed"
                    )
                    err_m = str(
                        (
                            (res.get("error") or res.get("message"))
                            if isinstance(res, dict)
                            else None
                        )
                        or "Échec de l'opération Desktop."
                    )
                    err_streak += 1
                    if err_c == "desktop_private":
                        abort_reason = "desktop_private"
                        self.current_mode = DESKTOP_MODE_PRIVATE
                    elif err_c == "desktop_offline":
                        abort_reason = "desktop_offline"
                    _resp = {
                        "status": "error",
                        "error_code": err_c,
                        "message": err_m,
                    }
                else:
                    err_streak = 0
                    last_succeeded_fn = fn_name
                    if action in DESKTOP_MUTATING_ACTIONS or fn_name == "desktop_select_monitor":
                        has_mutating_or_monitor_change = True

                    _resp = {"status": "success"}
                    for k, v in res.items():
                        if k in ("ok", "type", "req_id", "image_base64", "audio_base64"):
                            continue
                        _resp[k] = v

                    if res.get("image_base64"):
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
                    if res.get("audio_base64"):
                        mime = str(res.get("mime_type") or "audio/webm")
                        pending_inline_parts.append({
                            "inlineData": {
                                "mimeType": mime,
                                "data": res["audio_base64"],
                            }
                        })
                        _resp.setdefault(
                            "message",
                            "Extrait audio système joint au format multimodal.",
                        )
            except DesktopAccessDeniedError as exc:
                err_streak += 1
                if exc.error_code == "desktop_private":
                    abort_reason = "desktop_private"
                    self.current_mode = DESKTOP_MODE_PRIVATE
                _resp = {
                    "status": "error",
                    "error_code": exc.error_code,
                    "message": str(exc),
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
            response_parts.append({"functionResponse": _fr})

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
            has_mutating_or_monitor_change
            and last_succeeded_fn != "desktop_screenshot"
            and abort_reason is None
        ):
            try:
                if self.events:
                    dev_lbl = self.device_name or self.device_id or self.sid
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
                )
                self._sync_live_snapshot()
                if (
                    isinstance(post_res, dict)
                    and post_res.get("ok")
                    and post_res.get("image_base64")
                ):
                    pending_inline_parts.append({
                        "inlineData": {
                            "mimeType": str(post_res.get("mime_type") or "image/jpeg"),
                            "data": post_res["image_base64"],
                        }
                    })
                elif (
                    isinstance(post_res, dict)
                    and post_res.get("error_code") == "desktop_private"
                ):
                    abort_reason = "desktop_private"
                    self.current_mode = DESKTOP_MODE_PRIVATE
            except DesktopAccessDeniedError as exc:
                if exc.error_code == "desktop_private":
                    abort_reason = "desktop_private"
                    self.current_mode = DESKTOP_MODE_PRIVATE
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
