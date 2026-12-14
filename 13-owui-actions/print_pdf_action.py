# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Print / PDF
author: Wilfried BARNAVON
version: 6.37.0.1
description: Outil d'exportation du message courant vers un document PDF formaté pour l'impression.
icon_url: data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSIyNCIgaGVpZ2h0PSIyNCIgdmlld0JveD0iMCAwIDI0IDI0IiBmaWxsPSJub25lIiBzdHJva2U9ImN1cnJlbnRDb2xvciIgc3Ryb2tlLXdpZHRoPSIyIiBzdHJva2UtbGluZWNhcD0icm91bmQiIHN0cm9rZS1saW5lam9pbj0icm91bmQiPjxwYXRoIGQ9Ik0xNCAySDZhMiAyIDAgMCAwLTIgMnYxNmEyIDIgMCAwIDAgMiAyaDEyYTIgMiAwIDAgMCAyLTJWOHoiLz48cG9seWxpbmUgcG9pbnRzPSIxNCAyIDE0IDggMjAgOCIvPjxsaW5lIHgxPSIxMiIgeTE9IjEyIiB4Mj0iMTIiIHkyPSIxOCIvPjxwb2x5bGluZSBwb2ludHM9IjkgMTUgMTIgMTggMTUgMTUiLz48L3N2Zz4=
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Internationalisation echo_i18n des statuts, toasts et appel EchoUI.get_print_isolation_js.
# 6.35.1.1: Masquage UI de Valves.priority via json_schema_extra={"hidden": True}.
# 6.18.23.1: Ciblage exclusif du message courant (#message-{safe_msg_id}) sans repli global sur le fil de discussion.
# 5.231.46.1: Remplacement de l'appel direct __event_call__ par events.call_execute (conformité UCTP, traçage EchoWM et double transport).
# 5.226.18.0: Alignement sur le versioning global ECHO.

import re
import sys
import logging
from typing import Optional, Any
from pydantic import BaseModel, Field

sys.path.append("/app/backend/echo_libs")
from echo_events import EchoEvents
import echo_i18n
from echo_ui import EchoUI

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ==============================================================================
# CLASSE ACTION OWUI
# ==============================================================================

class Action:
    """Action ECHO — Impression et Export PDF du message courant via impression native du navigateur.

    Workflow :
    1. Extrait l'identifiant du message et isole exclusivement #message-{id} via EchoUI.
    2. Appelle window.print() → boîte de dialogue système du navigateur.
    3. L'utilisateur choisit l'imprimante ou 'Enregistrer en PDF'.
    4. Nettoyage DOM via l'événement afterprint.
    """

    class Valves(BaseModel):
        priority: int = Field(
            default=100,
            json_schema_extra={"hidden": True},
            description="Priorité d'affichage (100 = Tout à la fin)."
        )

    def __init__(self):
        self.valves = self.Valves()

    async def action(
        self,
        body: dict,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None,
        **kwargs,
    ) -> Optional[dict]:

        uid = (__user__ or {}).get("id", "")
        cid = (__metadata__ or {}).get("chat_id") or body.get("chat_id") or ""
        lang = echo_i18n.resolve_backend_lang(
            user_id=uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=cid)

        if not __event_call__:
            await events.toast(
                echo_i18n.t("echo.action.pdf.event_call_unavailable", lang),
                "error",
            )
            return None

        raw_msg_id = str((__metadata__ or {}).get("message_id") or body.get("id") or "").strip()
        safe_msg_id = re.sub(r"[^A-Za-z0-9_-]", "", raw_msg_id)
        if not safe_msg_id:
            await events.toast(
                echo_i18n.t("echo.action.pdf.message_id_not_found", lang),
                "error",
            )
            return None

        await events.status(
            echo_i18n.t("echo.action.pdf.opening_dialog", lang),
            False,
        )
        await events.toast(
            echo_i18n.t("echo.action.pdf.dialog_hint", lang),
            "info",
        )

        js_logic = EchoUI.get_print_isolation_js(
            f"#message-{safe_msg_id}", lang=lang
        )

        result = await events.call_execute(js_logic)

        if not isinstance(result, dict):
            logger.error(f"[PRINT-PDF] Résultat JS non reçu : {result!r}")
            await events.status(
                echo_i18n.t("echo.action.pdf.no_result", lang), True
            )
            await events.toast(
                echo_i18n.t("echo.action.pdf.js_no_result_toast", lang),
                "error",
            )
            return None

        if result.get("success"):
            await events.status(
                echo_i18n.t("echo.action.pdf.completed", lang), True
            )
        else:
            error_msg = result.get(
                "error", echo_i18n.t("echo.action.pdf.unknown_error", lang)
            )
            logger.error(f"[PRINT-PDF] Échec : {error_msg}")
            await events.status(
                echo_i18n.t("echo.action.pdf.failed", lang), True
            )
            await events.toast(
                echo_i18n.t(
                    "echo.action.pdf.error_toast", lang, error=error_msg
                ),
                "error",
            )

        return None
