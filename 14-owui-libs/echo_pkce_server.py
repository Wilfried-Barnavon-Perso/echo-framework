# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO PKCE Callback Server
author: Wilfried BARNAVON
version: 6.37.0.1
description: Serveur de callback OAuth2 asyncio TCP pour le flow PKCE ECHO.
             Extrait et isolé depuis echo_auth.py.
             Écoute sur localhost:{port} — accessible uniquement via tunnel SSH.
             Place le code reçu dans une asyncio.Queue pour le pipe background task.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Internationalisation echo_i18n des pages HTML et parsing Accept-Language.
# 5.226.18.0: Alignement sur le versioning global ECHO.

import asyncio
import html
import logging
from typing import Optional
from urllib.parse import urlparse, parse_qs

import echo_i18n

logger = logging.getLogger("echo.pkce_server")


class EchoPKCECallbackServer:
    """
    Serveur TCP asyncio minimaliste pour recevoir le redirect OAuth2 de Google.

    Écoute sur localhost uniquement — jamais sur 0.0.0.0.
    Accessible uniquement via le tunnel SSH authentifié.
    """

    def __init__(self):
        self._server:         Optional[asyncio.Server] = None
        self._code_queue:     Optional[asyncio.Queue]  = None
        self._expected_state: str = ""
        self._callback_port:  int = 0

    async def start(self, callback_port: int, expected_state: str) -> asyncio.Queue:
        """
        Démarre le serveur TCP sur localhost:{callback_port}.
        Retourne la Queue dans laquelle sera déposé le code OAuth2 ou une erreur.
        Usage : code_or_error = await queue.get()
        """
        self._callback_port  = callback_port
        self._expected_state = expected_state
        self._code_queue     = asyncio.Queue(maxsize=1)

        self._server = await asyncio.start_server(
            self._handle_callback,
            "127.0.0.1",       # localhost uniquement — pas 0.0.0.0
            callback_port,
        )
        logger.info(f"[ECHO PKCE] Serveur callback démarré sur localhost:{callback_port}")
        return self._code_queue

    async def stop(self) -> None:
        """Arrête proprement le serveur TCP."""
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
            logger.info(f"[ECHO PKCE] Serveur callback arrêté (port {self._callback_port}).")

    # ------------------------------------------------------------------
    # Handler interne
    # ------------------------------------------------------------------

    async def _handle_callback(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """
        Parse la requête HTTP GET de Google.
        Format : GET /callback?code=4/0AX...&state=abc HTTP/1.1
        """
        try:
            raw = await asyncio.wait_for(reader.read(8192), timeout=15)
            raw_text = raw.decode(errors="replace")
            request_line = raw_text.split("\r\n")[0]
            logger.debug(f"[ECHO PKCE] Requête reçue : {request_line[:120]}")

            body, status_code = self._parse_request(
                request_line, raw_request=raw_text
            )

            response = (
                f"HTTP/1.1 {status_code}\r\n"
                "Content-Type: text/html; charset=utf-8\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode() + body

            writer.write(response)
            await writer.drain()

        except asyncio.TimeoutError:
            logger.warning("[ECHO PKCE] Timeout lecture requête callback.")
        except Exception as e:
            logger.error(f"[ECHO PKCE] Erreur handler callback : {e}")
        finally:
            writer.close()

    @staticmethod
    def _extract_accept_language(raw_text: str) -> str:
        """Extrait et normalise la langue depuis les en-têtes HTTP bruts."""
        for line in raw_text.splitlines()[1:]:
            if not line.strip():
                break
            if ":" in line:
                name, val = line.split(":", 1)
                if name.strip().lower() == "accept-language":
                    return echo_i18n.normalize_lang(val.strip())
        return echo_i18n.normalize_lang(echo_i18n.get_default_locale())

    def _parse_request(
        self, request_line: str, raw_request: Optional[str] = None
    ) -> tuple:
        """
        Extrait code + state de la request line.
        Retourne (body_html: bytes, http_status: str).
        Dépose dans la Queue : le code (str) ou "ERROR:..." (str).
        """
        lang = self._extract_accept_language(raw_request or request_line)
        _STYLE = (
            "font-family:'Segoe UI',sans-serif;"
            "display:flex;flex-direction:column;align-items:center;"
            "justify-content:center;height:100vh;margin:0;"
            "background:#0f0f0f;color:#e0e0e0;"
        )

        # Requête non-GET ou chemin inconnu
        if "GET" not in request_line or "/callback" not in request_line:
            idle_txt = html.escape(
                echo_i18n.t("echo.lib.pkce.callback_idle", lang)
            )
            return (
                f"<html lang=\"{lang}\"><body>{idle_txt}</body></html>"
                .encode("utf-8"),
                "200 OK",
            )

        try:
            path = request_line.split(" ")[1]
        except IndexError:
            bad_txt = html.escape(
                echo_i18n.t("echo.lib.pkce.bad_request", lang)
            )
            return (
                f"<html lang=\"{lang}\"><body>{bad_txt}</body></html>"
                .encode("utf-8"),
                "400 Bad Request",
            )

        qs    = parse_qs(urlparse(path).query)
        code  = qs.get("code",  [None])[0]
        state = qs.get("state", [None])[0]
        error = qs.get("error", [None])[0]

        # Erreur Google
        if error:
            err_desc = qs.get("error_description", [""])[0]
            self._safe_put(f"ERROR:google:{error}:{err_desc}")
            err_title = html.escape(
                echo_i18n.t("echo.lib.pkce.google_error_title", lang)
            )
            err_retry = html.escape(
                echo_i18n.t("echo.lib.pkce.google_error_retry", lang)
            )
            safe_err = html.escape(str(error))
            safe_desc = html.escape(str(err_desc))
            body = (
                f"<html lang=\"{lang}\"><body style='{_STYLE}'>"
                f"<h2>{err_title}</h2>"
                f"<p>{safe_err}: {safe_desc}</p>"
                f"<p>{err_retry}</p>"
                f"</body></html>"
            ).encode("utf-8")
            return body, "400 Bad Request"

        # State invalide (protection CSRF)
        if state != self._expected_state:
            logger.warning(f"[ECHO PKCE] State mismatch — possible CSRF. Reçu: {state!r}")
            self._safe_put("ERROR:state_mismatch")
            inv_title = html.escape(
                echo_i18n.t("echo.lib.pkce.invalid_session_title", lang)
            )
            inv_desc = html.escape(
                echo_i18n.t("echo.lib.pkce.invalid_session_desc", lang)
            )
            body = (
                f"<html lang=\"{lang}\"><body style='{_STYLE}'>"
                f"<h2>{inv_title}</h2>"
                f"<p>{inv_desc}</p>"
                f"</body></html>"
            ).encode("utf-8")
            return body, "400 Bad Request"

        # Code valide
        if code:
            self._safe_put(code)
            ok_title = html.escape(
                echo_i18n.t("echo.lib.pkce.auth_granted_title", lang)
            )
            ok_fin = html.escape(
                echo_i18n.t("echo.lib.pkce.auth_finalizing", lang)
            )
            ok_close = html.escape(
                echo_i18n.t("echo.lib.pkce.can_close_tab", lang)
            )
            body = (
                f"<html lang=\"{lang}\"><body style='{_STYLE}'>"
                f"<h2>{ok_title}</h2>"
                f"<p>{ok_fin}</p>"
                f"<p style='color:#888'>{ok_close}</p>"
                f"<script>setTimeout(()=>window.close(),3000)</script>"
                f"</body></html>"
            ).encode("utf-8")
            return body, "200 OK"

        # Aucun paramètre utile
        miss_txt = html.escape(
            echo_i18n.t("echo.lib.pkce.missing_params", lang)
        )
        return (
            f"<html lang=\"{lang}\"><body>{miss_txt}</body></html>"
            .encode("utf-8"),
            "400 Bad Request",
        )

    def _safe_put(self, value: str) -> None:
        """Dépose dans la Queue sans bloquer (ignore si pleine)."""
        try:
            self._code_queue.put_nowait(value)
        except asyncio.QueueFull:
            logger.warning("[ECHO PKCE] Queue pleine — code ignoré.")
