# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Remote Desktop Engine
author: Wilfried BARNAVON & ECHO Team
version: 6.42.4.1
description: Composant système interne : ECHO Remote Desktop Engine.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.42.4.1: Exposition clipboard_enabled dans list_desktop_devices et documentation de la matrice à 6 modes (ajout remote_console).
# 6.41.12.1: Exposition session_locked dans list_desktop_devices et toast warning + avertissement LLM dans observe_desktop si session verrouillée.
# 6.41.0.1: Retrait encodeur_ui/active_encoder/audio_active de list_desktop_devices, ajout bound_to_this_chat/other et propagation chat_id.
# 6.39.6.2: Ajout outil direct observe_desktop (i18n echo.tool.desktop.*), correctif user_id/chat_id/lang delegate_desktop_agent et 5 modes.
# 6.38.2.1: Création de desktop_engine_tool (list_desktop_devices, open_desktop_ui, delegate_desktop_agent).

import sys
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

sys.path.append("/app/backend/echo_libs")
from echo_constants import (  # noqa: E402
    DESKTOP_MODE_LOCAL_ONLY,
    ECHO_SUBAGENT_CHECKPOINT_TIMEOUT_SEC,
    ECHO_SUBAGENT_CHECKPOINT_TURNS,
    ECHO_SUBAGENT_CONTEXT,
    get_headless_block_reason,
)
from echo_core import echo_tool, wrap_tool_output  # noqa: E402
from echo_desktop_lib import (  # noqa: E402
    DesktopToolDispatcher,
    list_user_desktops,
    observe_desktop_clip,
    open_desktop_ui_tab,
    resolve_target_desktop,
)
from echo_events import EchoEvents  # noqa: E402
from echo_paths import sanitize_echo_id  # noqa: E402
from echo_subagent_hub import EchoSubagentController, validate_or_create_sub_sid  # noqa: E402

try:
    import echo_i18n
except ImportError:
    echo_i18n = None


def _desktop_lang(user_id: Optional[str], metadata: Optional[dict] = None) -> str:
    if echo_i18n is not None:
        return echo_i18n.resolve_backend_lang(
            user_id=None if user_id in (None, "system", "anonymous") else user_id,
            meta_vars=(metadata or {}).get("variables")
            if isinstance(metadata, dict)
            else None,
        )
    return "en"


class Tools:
    """Outils ECHO de supervision visuelle/audio et pilotage de postes Windows distants."""

    class Valves(BaseModel):
        RPC_TIMEOUT_SEC: int = Field(
            default=30,
            description="Timeout RPC vers l'agent bureau distant (sec).",
        )

    def __init__(self) -> None:
        self.valves = self.Valves()

    @echo_tool
    async def list_desktop_devices(
        self,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
    ) -> dict:
        """Liste les PC Windows distants appairés de l'utilisateur avec leur mode (6 niveaux) et capacités IA.

        L'observation audiovisuelle IA (`observe_desktop` / `desktop_observe` via fMP4 RAM) est
        disponible dès que `ai_can_observe` vaut `True` et que le poste n'est pas lié à une autre conversation.
        """
        uid = (__user__ or {}).get("id", "anonymous")
        chat_id = str((__metadata__ or {}).get("chat_id") or "").strip()
        devices = list_user_desktops(uid)
        if not devices:
            return wrap_tool_output(
                text=(
                    "Aucun PC Windows distant appairé n'est enregistré pour cet utilisateur. "
                    "Ouvrez Réglages → Bureau distant dans ECHO-UI pour appairer un poste."
                ),
                status={"status": "success", "count": 0, "devices": []},
            )

        lines = [
            f"### PC distants enregistrés ({len(devices)})",
        ]
        llm_devices = []
        for dev in devices:
            name = dev.get("name") or dev.get("device_id")
            dev_id = dev.get("device_id") or ""
            online_lbl = "En ligne" if dev.get("online") else "Hors ligne"
            mode = dev.get("mode") or DESKTOP_MODE_LOCAL_ONLY
            ai_obs = bool(dev.get("ai_can_observe", False))
            ai_ctrl = bool(dev.get("ai_can_control", False))
            clip_on = bool(dev.get("clipboard_enabled", False))
            monitors = dev.get("monitors") or []
            bound_cid = str(dev.get("bound_chat_id") or "").strip()
            bound_to_this_chat = bool(chat_id and bound_cid == chat_id)
            bound_to_other_chat = bool(bound_cid and (not chat_id or bound_cid != chat_id))
            tok_warn = " | ⚠️ Jeton expiré" if dev.get("token_expired") else ""
            bound_note = " | 🔒 Lié à une autre conversation" if bound_to_other_chat else ""
            lines.append(
                f"- **{name}** (`{dev_id}`) : {online_lbl} | mode=`{mode}` | "
                f"ai_can_observe=`{ai_obs}` | ai_can_control=`{ai_ctrl}` | "
                f"clipboard_enabled=`{clip_on}` | "
                f"session_locked=`{bool(dev.get('session_locked'))}` | "
                f"écrans={len(monitors)}{bound_note}{tok_warn}"
            )
            llm_devices.append({
                "device_id": dev_id,
                "name": name,
                "os_info": dev.get("os_info") or "",
                "online": bool(dev.get("online", False)),
                "mode": mode,
                "ai_can_observe": ai_obs,
                "ai_can_control": ai_ctrl,
                "clipboard_enabled": clip_on,
                "session_locked": bool(dev.get("session_locked")),
                "monitor_id": int(dev.get("monitor_id") or 0),
                "monitors": monitors,
                "bound_to_this_chat": bound_to_this_chat,
                "bound_to_other_chat": bound_to_other_chat,
                "token_expired": bool(dev.get("token_expired", False)),
            })
        return wrap_tool_output(
            text="\n".join(lines),
            status={"status": "success", "count": len(llm_devices), "devices": llm_devices},
        )

    @echo_tool
    async def observe_desktop(
        self,
        query: str,
        device_id: Optional[str] = None,
        duration_sec: float = 5.0,
        fps: float = 1.0,
        include_audio: bool = True,
        monitor_id: Optional[str] = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Any = None,
    ) -> dict:
        """Observe ponctuellement un PC Windows distant (vidéo + audio système fMP4 en RAM) en un tour sans sous-agent."""
        uid = (__user__ or {}).get("id", "anonymous")
        chat_id = (__metadata__ or {}).get("chat_id") or "default"
        lang = _desktop_lang(uid, __metadata__)

        dev, err_code, err_msg = resolve_target_desktop(
            uid,
            device_id=device_id,
            require_online=True,
            require_ai_observe=True,
            chat_id=chat_id,
        )
        if err_code or not dev:
            return wrap_tool_output(
                text=f"❌ {err_msg or 'PC distant indisponible pour observation IA.'}",
                status={
                    "status": "error",
                    "error_code": err_code or "desktop_unavailable",
                },
            )

        dev_id = str(dev.get("device_id") or "")
        dev_label = str(dev.get("name") or dev_id)
        locked = bool(dev.get("session_locked"))
        if locked and __event_emitter__:
            warn_fallback = f"⚠️ Session Windows verrouillée sur {dev_label} : l'IA observe l'écran de verrouillage."
            warn_msg = (
                echo_i18n.t("echo.tool.desktop.session_locked_warning", lang, device_name=dev_label)
                if echo_i18n is not None
                else warn_fallback
            )
            if warn_msg == "echo.tool.desktop.session_locked_warning":
                warn_msg = warn_fallback
            await EchoEvents(__event_emitter__, None, user_id=uid, chat_id=chat_id).toast(
                warn_msg, level="warning"
            )
        if __event_emitter__:
            events = EchoEvents(__event_emitter__, None, user_id=uid, chat_id=chat_id)
            st_msg = (
                echo_i18n.t("echo.tool.desktop.observing", lang, device_name=dev_label)
                if echo_i18n is not None
                else f"🎬 Observation audiovisuelle du bureau distant ({dev_label})..."
            )
            if st_msg == "echo.tool.desktop.observing":
                st_msg = f"🎬 Observation audiovisuelle du bureau distant ({dev_label})..."
            await events.status(st_msg, done=False)

        res = await observe_desktop_clip(
            user_id=uid,
            device_id=dev_id,
            query=query,
            duration_sec=duration_sec,
            fps=fps,
            include_audio=include_audio,
            monitor_id=monitor_id,
            model_id="MODEL_APOLLO",
            chat_id=chat_id,
            lang=lang,
        )
        if __event_emitter__:
            events = EchoEvents(__event_emitter__, None, user_id=uid, chat_id=chat_id)
            key = (
                "echo.tool.desktop.observed"
                if res.get("ok")
                else "echo.tool.desktop.observe_failed"
            )
            fallback_done = (
                f"🎬 Observation terminée ({dev_label})."
                if res.get("ok")
                else f"⚠️ Échec de l'observation ({dev_label})."
            )
            done_msg = (
                echo_i18n.t(key, lang, device_name=dev_label)
                if echo_i18n is not None
                else fallback_done
            )
            if done_msg == key:
                done_msg = fallback_done
            await events.status(done_msg, done=True)

        if not res.get("ok"):
            return wrap_tool_output(
                text=f"❌ {res.get('error') or 'Échec de l’observation audiovisuelle.'}",
                status={
                    "status": "error",
                    "error_code": res.get("error_code") or "desktop_observe_failed",
                },
            )

        trunc_note = " | ⚠️ clip tronqué à 30 MiB" if res.get("truncated_by_size") else ""
        lock_prefix = (
            "⚠️ Session Windows verrouillée : l'image montre l'écran de verrouillage Windows, "
            "pas le bureau. Aucune action motrice n'est possible avant un déverrouillage physique "
            "par L'Utilisateur.\n\n"
            if locked
            else ""
        )
        header = (
            f"{lock_prefix}🎬 **Observation `{dev_label}`** "
            f"({res.get('duration_sec', 0):.1f}s @ {res.get('fps', 1.0):g} fps, "
            f"audio={'oui' if res.get('audio_included') else 'non'}{trunc_note}) :"
        )
        return wrap_tool_output(
            text=f"{header}\n\n{res.get('analysis', '')}",
            status={
                "status": "success",
                "device_id": dev_id,
                "duration_sec": res.get("duration_sec"),
                "fps": res.get("fps"),
                "audio_included": res.get("audio_included"),
                "size_bytes": res.get("size_bytes"),
                "truncated_by_size": bool(res.get("truncated_by_size", False)),
            },
        )

    @echo_tool
    async def open_desktop_ui(
        self,
        device_id: Optional[str] = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> dict:
        """Ouvre l'onglet natif Bureau distant dans ECHO-UI sur le PC distant sélectionné."""
        block_reason = get_headless_block_reason(__metadata__)
        if block_reason:
            return wrap_tool_output(
                text=f"⛔ {block_reason}",
                status={"status": "error", "error_code": "headless_blocked"},
            )

        uid = (__user__ or {}).get("id", "anonymous")
        chat_id = (__metadata__ or {}).get("chat_id") or "default"
        dev, err_code, err_msg = resolve_target_desktop(
            uid,
            device_id=device_id,
            require_online=False,
            require_ai_observe=False,
        )
        if err_code or not dev:
            return wrap_tool_output(
                text=f"❌ {err_msg or 'PC distant introuvable.'}",
                status={"status": "error", "error_code": err_code or "device_not_found"},
            )

        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=chat_id)
        payload = await open_desktop_ui_tab(
            uid,
            chat_id,
            dev["device_id"],
            dev.get("name", ""),
            events=events,
        )
        lang = _desktop_lang(uid, __metadata__)
        dev_label = dev.get("name") or dev["device_id"]
        opened_msg = (
            echo_i18n.t("echo.tool.desktop.opened_ui", lang, device_name=dev_label)
            if echo_i18n is not None
            else f"🖥️ Onglet Bureau distant ouvert ({dev_label})."
        )
        if opened_msg == "echo.tool.desktop.opened_ui":
            opened_msg = f"🖥️ Onglet Bureau distant ouvert ({dev_label})."
        if __event_emitter__:
            await events.status(opened_msg, done=True)

        return wrap_tool_output(
            text=f"✅ {opened_msg}",
            status={
                "status": "success",
                "chat_id": chat_id,
                "device_id": dev["device_id"],
                "payload": payload,
            },
        )

    @echo_tool
    async def delegate_desktop_agent(
        self,
        task_objective: str,
        device_id: Optional[str] = None,
        sub_sid: Optional[str] = None,
        cohort_id: Optional[str] = None,
        target_model_key: Literal[
            "MODEL_ZEPHYR",
            "MODEL_APOLLO",
            "MODEL_PROMETHEUS",
            "MODEL_ATHENA",
        ] = "MODEL_APOLLO",
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_call__: Any = None,
        __event_emitter__: Any = None,
    ) -> dict:
        """Délègue une mission multi-tours d'observation ou de pilotage d'un PC Windows distant au sous-agent.

        Utiliser `observe_desktop` pour une observation ponctuelle directe en 1 tour sans contrôle,
        et `delegate_desktop_agent` pour une interaction multi-tours (clics, saisies, vérifications).
        Disponible lorsque `ai_can_observe=True` (`agent_view`, `user_control`, `agent_control`) ;
        actions motrices autorisées uniquement en `agent_control` (`ai_can_control=True`).
        """
        sub_context = ECHO_SUBAGENT_CONTEXT.get() or {}
        chat_id = (__metadata__ or {}).get("chat_id", "default_session")
        uid = (__user__ or {}).get("id", "anonymous")
        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=chat_id)

        is_sub = bool(sub_context.get("is_subagent"))
        parent_sub_sid = sub_context.get("sub_sid") if is_sub else None
        depth = int(sub_context.get("depth") or 1) + 1 if is_sub else 1
        group_id = sub_context.get("group_id") if is_sub else None
        if cohort_id and str(cohort_id).strip():
            clean_cid = sanitize_echo_id(str(cohort_id).strip(), fallback="cohort").replace("_", "-")
            norm_gid = clean_cid if clean_cid.startswith("phx_") else f"phx_{clean_cid}"
            if (not is_sub) or (not group_id):
                group_id = norm_gid

        sid = validate_or_create_sub_sid(sub_sid=sub_sid, prefix="thread_desktop")
        lang = _desktop_lang(uid, __metadata__)

        if events:
            dev_hint = (device_id or "").strip() or "PC"
            conn_msg = (
                echo_i18n.t("echo.tool.desktop.connecting", lang, device_name=dev_hint)
                if echo_i18n is not None
                else f"🖥️ Connexion au bureau distant ({dev_hint})..."
            )
            if conn_msg == "echo.tool.desktop.connecting":
                conn_msg = f"🖥️ Connexion au bureau distant ({dev_hint})..."
            await events.status(conn_msg, done=False)

        dispatcher = DesktopToolDispatcher(
            sid=sid,
            device_id=device_id,
            chat_id=chat_id,
            user_id=uid,
            events=events,
            rpc_timeout_sec=float(self.valves.RPC_TIMEOUT_SEC),
            lang=lang,
        )

        return await EchoSubagentController.run_or_resume(
            user_id=uid,
            chat_id=chat_id,
            lang=lang,
            sub_sid=sid,
            engine="desktop_agent",
            task=task_objective,
            target_model_key=target_model_key,
            slice_max_turns=ECHO_SUBAGENT_CHECKPOINT_TURNS,
            slice_timeout_sec=ECHO_SUBAGENT_CHECKPOINT_TIMEOUT_SEC,
            autonomous_slice=False,
            role_name="Bureau distant",
            group_id=group_id,
            parent_sid=parent_sub_sid,
            depth=depth,
            custom_dispatcher=dispatcher,
            __user__=__user__,
            __metadata__=__metadata__,
            __event_call__=__event_call__,
            __event_emitter__=__event_emitter__,
        )
