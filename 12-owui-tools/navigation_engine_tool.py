# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Navigation Engine
author: Wilfried BARNAVON & ECHO Team
version: 6.49.4.1
description: Composant système interne : ECHO Navigation Engine.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.49.4.1: Déclaration ECHO_TOOL_PACK='browser' et activation à la demande des outils navigateur.
# 6.45.1.1: Remplacement de tmp_stream_*.txt dans files/ par EchoGeminiClient.register_memory_stream + release_memory_stream en bloc finally dans analyze_web_page.  # noqa: E501
# 6.43.14.1: Remontée top-level des imports orjson et constantes echo_constants.
# 6.38.1.1: Repli dégradé en anglais ('en') lorsque echo_i18n est indisponible.
# 6.37.0.2: Internationalisation echo_i18n des statuts et propagation lang vers BrowserToolDispatcher.

import os
import time
import sys
import uuid
import urllib.parse
import orjson as json
from pydantic import BaseModel, Field
from typing import Optional, Literal, Any

sys.path.append("/app/backend/echo_libs")
from echo_events import EchoEvents
from echo_core import (
    echo_tool,
    wrap_tool_output,
    clamp_model,
)
from echo_state_manager import EchoStateManager
from echo_paths import get_echo_session_path, sanitize_echo_id
from echo_gemini_client import EchoGeminiClient
from echo_prompts import SYS_NAV_BROWSER
from echo_window_manager import get_window_manager
from echo_browser_lib import (
    BrowserToolDispatcher,
    EchoBrowserLib,
    req_to_browser,
    cleanup_expired_browserviews,
)
from echo_constants import (
    BROWSER_VIEWS_DIR_NAME,
    BROWSER_VIEW_STATUS,
    FILE_INGESTION_STATUS,
    PRUNE_CONTENT_THRESHOLD,
    DEFAULT_VISION_GRID_STEP,
    ECHO_SUBAGENT_CHECKPOINT_TURNS,
    ECHO_SUBAGENT_CHECKPOINT_TIMEOUT_SEC,
    ECHO_SUBAGENT_CONTEXT,
    ECHO_THINKING_TOOL_SPECIALIST,
    get_generation_config,
)
from echo_subagent_hub import (
    EchoSubagentController,
    extract_response_parts_and_text,
    validate_or_create_sub_sid,
)

try:
    import echo_i18n
    from echo_i18n import resolve_user_locale_tz
except ImportError:
    echo_i18n = None
    resolve_user_locale_tz = None


def _nav_lang(user_id: Optional[str], metadata: Optional[dict] = None) -> str:
    if echo_i18n is not None:
        return echo_i18n.resolve_backend_lang(
            user_id=None if user_id in (None, "system", "anonymous") else user_id,
            meta_vars=(metadata or {}).get("variables")
            if isinstance(metadata, dict)
            else None,
        )
    return "en"


async def _verify_engine_status(
    timeout: int,
    session_id: str,
    user_id: str,
    u_valves: Any,
    events: EchoEvents,
    chat_id: Optional[str] = None,
    lang: Optional[str] = None,
) -> bool:
    res = await req_to_browser(timeout, "/action", {"session_id": session_id, "action": "ping"}, user_id)
    if res.get("message") == "RESTART_REQUIRED" or res.get("error_type") == "SESSION_NOT_FOUND":
        eff_lang = lang or _nav_lang(user_id)
        init_msg = (
            echo_i18n.t("echo.tool.navigation.engine_initializing", eff_lang)
            if echo_i18n is not None
            else "🌐 Initializing browser engine..."
        )
        await events.status(init_msg, done=False)
        eff_locale, eff_tz = ("en-US", "UTC")
        if resolve_user_locale_tz is not None:
            try:
                loc, tz = resolve_user_locale_tz(user_id)
                eff_locale = loc or "en-US"
                eff_tz = tz or "UTC"
            except Exception:
                pass
        start_res = await req_to_browser(timeout, "/start_session", {
            "session_id": session_id,
            "chat_id": chat_id or session_id,
            "idle_timeout": 900,
            "mode": getattr(u_valves, 'BROWSER_MODE', 'desktop'),
            "locale": eff_locale,
            "timezone_id": eff_tz,
        }, user_id)
        return start_res.get("status") == "success"
    return True

ECHO_TOOL_PACK = "browser"


class Tools:
    class Valves(BaseModel):
        HTTP_TIMEOUT: int = Field(default=120, description="Timeout global (sec).")

    class UserValves(BaseModel):
        BROWSER_MODE: Literal["mobile", "desktop"] = Field(default="desktop", description="Mode de navigation")
        SHOW_BROWSER_HUD: bool = Field(default=True, description="Afficher le moniteur de navigation (HUD)")
        USE_MULTIMODAL_VISION: bool = Field(default=True, description="Fournir les captures d'écran à l'agent")
        VISION_GRID_STEP: int = Field(default=48, description="Pas de la grille de vision en pixels. La grille sera bicolore (Magenta/Cyan) avec des crénelures au quart du pas.")
        PRUNE_CONTENT_THRESHOLD: int = Field(default=1000, description="Seuil d'élagage (en caractères) des contenus lourds (A11y, HTML) obsolètes.")

    def __init__(self):
        self.valves = self.Valves()

    @echo_tool(on_demand=True)
    async def delegate_web_browsing(
        self,
        task_objective: str,
        start_url: Optional[str] = None,
        sub_sid: Optional[str] = None,
        cohort_id: Optional[str] = None,
        target_model_key: Literal["MODEL_ZEPHYR", "MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA"] = "MODEL_APOLLO",
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_call__: Any = None,
        __event_emitter__: Any = None,
    ) -> dict:
        """Délègue une navigation web interactive complexe (clics, formulaires, SPA) au Navigateur Autonome par tranches supervisées (reprise possible via sub_sid)."""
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
        sid = validate_or_create_sub_sid(sub_sid=sub_sid, prefix="thread_web")
        browser_session_id = parent_sub_sid if parent_sub_sid else sid

        u_valves = (__user__ or {}).get("valves", self.UserValves())

        async def _analyze_cb(url: str, query: str) -> Any:
            return await self.analyze_web_page(url, query, __user__, __metadata__, __event_call__, __event_emitter__)

        async def _archive_cb(url: str) -> Any:
            return await self.archive_web_page(url, __user__, __metadata__, __event_call__, __event_emitter__)

        dispatcher = BrowserToolDispatcher(
            sid=sid,
            browser_session_id=browser_session_id,
            chat_id=chat_id,
            user_id=uid,
            events=events,
            http_timeout=self.valves.HTTP_TIMEOUT,
            browser_mode=getattr(u_valves, "BROWSER_MODE", "desktop"),
            show_browser_hud=getattr(u_valves, "SHOW_BROWSER_HUD", True),
            use_multimodal_vision=getattr(u_valves, "USE_MULTIMODAL_VISION", True),
            vision_grid_step=getattr(u_valves, "VISION_GRID_STEP", DEFAULT_VISION_GRID_STEP),
            prune_threshold=getattr(u_valves, "PRUNE_CONTENT_THRESHOLD", PRUNE_CONTENT_THRESHOLD),
            analyze_page_cb=_analyze_cb,
            archive_page_cb=_archive_cb,
            lang=_nav_lang(uid, __metadata__),
        )

        return await EchoSubagentController.run_or_resume(
            user_id=uid,
            chat_id=chat_id,
            task=task_objective,
            sub_sid=sid,
            target_model_key=target_model_key,
            slice_max_turns=ECHO_SUBAGENT_CHECKPOINT_TURNS,
            slice_timeout_sec=ECHO_SUBAGENT_CHECKPOINT_TIMEOUT_SEC,
            autonomous_slice=False,
            engine="navigator",
            group_id=group_id,
            role_name="Navigateur Web",
            parent_sid=parent_sub_sid,
            depth=depth,
            start_url=start_url,
            custom_dispatcher=dispatcher,
            __user__=__user__,
            __metadata__=__metadata__,
            __event_emitter__=__event_emitter__,
            __event_call__=__event_call__,
        )

    @echo_tool(on_demand=False)
    async def analyze_web_page(self, url: str, query: str, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None, __event_call__: Any = None, __event_emitter__: Any = None) -> dict:
        """Extrait et analyse sémantiquement le contenu d'une URL connue pour répondre à une directive précise."""
        chat_id = (__metadata__ or {}).get("chat_id", "default_session")
        uid = (__user__ or {}).get("id", "anonymous")
        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=chat_id)
        lang = _nav_lang(uid, __metadata__)
        sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
        sub_sid = sub_ctx.get("sub_sid") if sub_ctx else None
        base_session_id = sub_sid if sub_sid else chat_id
        ephem_session_id = f"{base_session_id}_analyze_{uuid.uuid4().hex[:6]}"
        u_valves = (__user__ or {}).get("valves", self.UserValves())
        
        if not await _verify_engine_status(self.valves.HTTP_TIMEOUT, ephem_session_id, uid, u_valves, events, chat_id=chat_id, lang=lang):
            return wrap_tool_output(
                text="Erreur critique : Session perdue.",
                status={"status": "error", "error_code": "invalid_url"},
            )

        browser = EchoBrowserLib(self.valves.HTTP_TIMEOUT, ephem_session_id, uid, chat_id=chat_id)
        nav_res: Any = None
        try:
            await events.status(
                echo_i18n.t("echo.tool.navigation.navigating_to", lang, url=url)
                if echo_i18n is not None
                else f"🌐 Navigating to {url}..."
            )
            nav_res = await browser.action_browser_control(command="navigate", value=url)
            
            await events.status(
                echo_i18n.t("echo.tool.navigation.extracting_markdown", lang)
                if echo_i18n is not None
                else "🧠 Semantic Markdown extraction..."
            )
            res_action = await browser.action_inspect_page(target="read_text")
            markdown_text = res_action.get("content", "")
        finally:
            try:
                await browser.reset_session()
            except Exception:
                pass

        http_status = nav_res.get("http_status") if isinstance(nav_res, dict) else None
        http_status_text = (nav_res.get("http_status_text") or "").strip() if isinstance(nav_res, dict) else ""
        http_status_label = f"{http_status} {http_status_text}".strip() if http_status is not None else ""
        http_line = f"\nStatut HTTP reçu : {http_status_label}" if http_status is not None else ""

        mem_marker = EchoGeminiClient.register_memory_stream(markdown_text.encode("utf-8"))
        try:
            await events.status(
                echo_i18n.t("echo.tool.navigation.subagent_analyzing", lang)
                if echo_i18n is not None
                else "🧠 Subagent analyzing..."
            )

            analyse_model = clamp_model("MODEL_APOLLO", __metadata__, user_id=uid)
            payload = {
                "contents": [{"role": "user", "parts": [
                    {
                        "text": (
                            f"<instruction>\nLe Modèle doit analyser ce document Web pour accomplir cette tâche : "
                            f"{query}{http_line}\n"
                            "La réponse doit être factuelle, précise et issue du texte.\n</instruction>"
                        )
                    },
                    {"inlineData": {"mimeType": "text/plain", "data": mem_marker}},
                ]}],
                "systemInstruction": {"parts": [{"text": SYS_NAV_BROWSER}]},
                "generationConfig": get_generation_config(
                    analyse_model, override_thinking=ECHO_THINKING_TOOL_SPECIALIST
                ),
            }

            data, model_used, _ = await EchoGeminiClient.call_cascade(
                target_model_key=analyse_model,
                payload=payload,
                user_id=uid,
                metadata=__metadata__,
                events=events,
                timeout=120,
                include_thoughts=False,
                override_thinking=ECHO_THINKING_TOOL_SPECIALIST,
            )
        finally:
            EchoGeminiClient.release_memory_stream(mem_marker)

        if data is None:
            distillate = ""
        else:
            _, distillate = extract_response_parts_and_text(data)
        if not (distillate or "").strip():
            return wrap_tool_output(
                text=f"❌ Échec de l'analyse pour '{query}' (aucune réponse exploitable).",
                status={"status": "error", "error_code": "cascade_exhausted"},
                model_requested=analyse_model,
                model_used=model_used,
            )
        prefix = f"[HTTP {http_status_label}] " if http_status is not None and int(http_status) >= 400 else ""
        return wrap_tool_output(
            text=f"{prefix}Résultat de l'analyse pour '{query}' :\n{distillate}",
            status={"status": "success", "url": url},
            model_requested=analyse_model,
            model_used=model_used,
        )

    @echo_tool(on_demand=True)
    async def archive_web_page(self, url: str, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None, __event_call__: Any = None, __event_emitter__: Any = None) -> dict:
        """Archive le texte intégral d'une page Web en tâche de fond dans la Mémoire Vectorielle de la session."""
        chat_id = (__metadata__ or {}).get("chat_id", "default_session")
        uid = (__user__ or {}).get("id", "anonymous")
        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=chat_id)
        lang = _nav_lang(uid, __metadata__)
        sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
        sub_sid = sub_ctx.get("sub_sid") if sub_ctx else None
        base_session_id = sub_sid if sub_sid else chat_id
        ephem_session_id = f"{base_session_id}_archive_{uuid.uuid4().hex[:6]}"
        u_valves = (__user__ or {}).get("valves", self.UserValves())
        
        if not await _verify_engine_status(self.valves.HTTP_TIMEOUT, ephem_session_id, uid, u_valves, events, chat_id=chat_id, lang=lang):
            return wrap_tool_output(
                text="Erreur critique : Session perdue.",
                status={"status": "error", "error_code": "session_lost"},
            )

        browser = EchoBrowserLib(self.valves.HTTP_TIMEOUT, ephem_session_id, uid, chat_id=chat_id)
        nav_res: Any = None
        try:
            await events.status(
                echo_i18n.t("echo.tool.navigation.navigating_to", lang, url=url)
                if echo_i18n is not None
                else f"🌐 Navigating to {url}..."
            )
            nav_res = await browser.action_browser_control(command="navigate", value=url)
            
            await events.status(
                echo_i18n.t("echo.tool.navigation.extracting_markdown", lang)
                if echo_i18n is not None
                else "🧠 Semantic extraction (Markdown)..."
            )
            res_action = await browser.action_inspect_page(target="read_text")
            markdown_text = res_action.get("content", "")
        finally:
            try:
                await browser.reset_session()
            except Exception:
                pass

        http_status = nav_res.get("http_status") if isinstance(nav_res, dict) else None
        http_status_text = (nav_res.get("http_status_text") or "").strip() if isinstance(nav_res, dict) else ""
        http_status_label = f"{http_status} {http_status_text}".strip() if http_status is not None else ""

        if not markdown_text:
            if http_status is not None:
                return wrap_tool_output(
                    text=f"Erreur : Échec de l'extraction du texte (HTTP {http_status_label}).",
                    status={"status": "error", "error_code": "extraction_failed", "http_status": http_status},
                )
            return wrap_tool_output(
                text="Erreur : Échec de l'extraction du texte.",
                status={"status": "error", "error_code": "extraction_failed"},
            )
            
        domain = urllib.parse.urlparse(url).netloc.replace(".", "_") or "web_page"
        short_uuid = uuid.uuid4().hex[:6]
        file_id = f"ARCHIVE_{domain}_{short_uuid}"
        filename = f"{domain}_{short_uuid}_archive.md"
        
        vault_dir = get_echo_session_path(uid, chat_id, "files")
        os.makedirs(vault_dir, exist_ok=True)
        filepath = os.path.join(vault_dir, filename)
        
        http_header = f"Statut HTTP : {http_status_label}\n\n" if http_status is not None else ""
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"# Archive Web : {url}\n\n{http_header}{markdown_text}")
            
        state_manager = EchoStateManager(user_id=uid, chat_id=chat_id)
        state_manager.save_resource(
            id=file_id, name=filename, resource_type='codex',
            status=FILE_INGESTION_STATUS['PENDING_INGESTION'], mime='text/markdown',
            storage_path=filepath
        )
        
        await events.status(
            echo_i18n.t(
                "echo.tool.navigation.archive_saved", lang, filename=filename
            )
            if echo_i18n is not None
            else f"✅ Archive {filename} saved.",
            done=True,
        )
        return wrap_tool_output(
            text=(
                f"Succès : La page {url} a été archivée physiquement ({filename}). "
                "Le processus d'ingestion vectorielle s'exécutera silencieusement en arrière-plan. "
                "Le Modèle peut poursuivre son analyse courante."
            ),
            status={"status": "success", "file_id": file_id, "filename": filename, "url": url},
        )

    @echo_tool(on_demand=True)
    async def web_browse_reset(self, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None, __event_call__: Any = None, __event_emitter__: Any = None) -> dict:
        """Réinitialise la session courante du Navigateur Autonome."""
        chat_id = (__metadata__ or {}).get("chat_id", "default_session")
        sub_ctx = ECHO_SUBAGENT_CONTEXT.get()
        sub_sid = sub_ctx.get("sub_sid") if sub_ctx else None
        browser_session_id = sub_sid if sub_sid else chat_id
        uid = (__user__ or {}).get("id", "anonymous")
        browser = EchoBrowserLib(self.valves.HTTP_TIMEOUT, browser_session_id, uid, chat_id=chat_id)
        res = await browser.reset_session()
        await cleanup_expired_browserviews(uid, chat_id, force_discard_sids={browser_session_id})
        if isinstance(res, dict) and res.get("status") == "error":
            err_txt = res.get("message") or res.get("error") or "Échec de réinitialisation."
            return wrap_tool_output(
                text=f"❌ {err_txt}",
                status={**res, "status": "error", "error_code": "browser_reset_failed"},
            )
        return wrap_tool_output(
            text="🚀 Navigateur réinitialisé.",
            status={**(res if isinstance(res, dict) else {}), "status": "success"},
        )

    @echo_tool(on_demand=True)
    async def get_browser_frames_history(self, depth: Optional[int] = 10, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None) -> dict:
        """Consulte l'historique des captures d'écran de navigation de la session."""
        chat_id = (__metadata__ or {}).get("chat_id") or "default_session"
        uid = (__user__ or {}).get("id", "anonymous")
        state_manager = EchoStateManager(user_id=uid, chat_id=chat_id)
        bv_dir = get_echo_session_path(uid, chat_id, BROWSER_VIEWS_DIR_NAME)
        files_dir = get_echo_session_path(uid, chat_id, "files")
        eff_depth = max(1, int(depth or 10))
        try:
            bv_resources = state_manager.get_resources(resource_type='browserview') or []
            legacy_media = [
                r for r in (state_manager.get_resources(resource_type='media') or [])
                if r['id'].startswith('U_') and '_C_' in r['id'] and '_T_' in r['id'] and str(r.get('name') or '').endswith('_frame.jpg')
            ]
            seen_ids = {r['id'] for r in bv_resources}
            nav_resources = bv_resources + [r for r in legacy_media if r['id'] not in seen_ids]
            nav_resources.sort(key=lambda r: r.get('created_at', 0), reverse=True)

            history, nouveaux = [], []
            for r in nav_resources:
                cand_names = {
                    n
                    for n in (
                        os.path.basename(str(r.get("name") or "")),
                        os.path.basename(str(r.get("storage_path") or "")),
                        f"{sanitize_echo_id(r['id'])}_frame.jpg",
                    )
                    if n
                }
                if not any(
                    os.path.isfile(os.path.join(base_d, cname))
                    for base_d in (bv_dir, files_dir)
                    for cname in cand_names
                ):
                    continue
                dt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.get('created_at', 0)))
                st = r.get('status', 'transient')
                raw_meta = r.get("metadata")
                meta = {}
                if isinstance(raw_meta, dict):
                    meta = raw_meta
                elif isinstance(raw_meta, str) and raw_meta:
                    try:
                        parsed = json.loads(raw_meta)
                        if isinstance(parsed, dict):
                            meta = parsed
                    except Exception:
                        meta = {}
                history.append({
                    "file_id": r["id"],
                    "date": dt,
                    "frame": r["name"],
                    "session_id": meta.get("session_id", ""),
                    "url": meta.get("url", ""),
                    "http_status": meta.get("http_status"),
                    "action": meta.get("action", ""),
                    "status": st,
                    "retained": st == BROWSER_VIEW_STATUS["RETAINED"],
                    "has_clip": bool(meta.get("clip_filename")),
                })
                nouveaux.append({"nom": r['name'], "id": r['id'], "mime": r.get('mime') or 'image/jpeg', "statut": st})
                if len(history) >= eff_depth:
                    break

            return wrap_tool_output(
                text=json.dumps(history, option=json.OPT_INDENT_2).decode('utf-8'),
                status={"status": "success", "frames": nouveaux},
            )
        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur : {str(e)}",
                status={"status": "error", "error_code": "history_error"},
            )

    @echo_tool(on_demand=True)
    async def retain_browser_frame(
        self,
        file_id: str,
        retain: bool = True,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
    ) -> dict:
        """Marque une capture de navigation comme conservée durablement ou éphémère."""
        chat_id = (__metadata__ or {}).get("chat_id")
        uid = (__user__ or {}).get("id", "anonymous")
        if not chat_id:
            return wrap_tool_output(
                text="❌ Contexte de session introuvable.",
                status={"status": "error", "error_code": "missing_context"},
            )
        state_manager = EchoStateManager(user_id=uid, chat_id=chat_id)
        res = state_manager.get_resource(file_id)
        if not res or (
            res.get("resource_type") != "browserview"
            and not str(res.get("name") or "").endswith("_frame.jpg")
        ):
            return wrap_tool_output(
                text=f"❌ Capture navigateur `{file_id}` introuvable.",
                status={"status": "error", "error_code": "not_found"},
            )

        raw_meta = res.get("metadata")
        meta = {}
        if isinstance(raw_meta, dict):
            meta = dict(raw_meta)
        elif isinstance(raw_meta, str) and raw_meta:
            try:
                parsed = json.loads(raw_meta)
                if isinstance(parsed, dict):
                    meta = parsed
            except Exception:
                meta = {}
        meta["retained"] = bool(retain)
        new_status = BROWSER_VIEW_STATUS["RETAINED"] if retain else BROWSER_VIEW_STATUS["TRANSIENT"]
        state_manager.update_resource_fields(
            file_id,
            status=new_status,
            metadata=json.dumps(meta).decode("utf-8"),
        )
        try:
            wm = get_window_manager()
            safe_cid = sanitize_echo_id(chat_id)
            await wm.broadcast_browser_frame(
                uid,
                chat_id,
                {
                    "session_id": meta.get("session_id") or chat_id,
                    "file_id": file_id,
                    "filename": res.get("name") or f"{file_id}_frame.jpg",
                    "url": meta.get("url", ""),
                    "action": meta.get("action", ""),
                    "timestamp": meta.get("timestamp", res.get("created_at", 0)),
                    "status": new_status,
                    "retained": bool(retain),
                    "image_url": f"/echo/v1/cognition/{safe_cid}/browser-frames/{file_id}/image",
                    "clip_url": (
                        f"/echo/v1/cognition/{safe_cid}/browser-frames/{file_id}/clip"
                        if meta.get("clip_filename")
                        else ""
                    ),
                    "clip_duration_ms": int(meta.get("clip_duration_ms") or 0),
                    "clip_size_bytes": int(meta.get("clip_size_bytes") or 0),
                },
            )
        except Exception:
            pass
        if not retain:
            await cleanup_expired_browserviews(uid, chat_id)
        return wrap_tool_output(
            text=f"✅ Capture `{file_id}` marquée comme `{new_status}`.",
            status={"status": "success", "file_id": file_id, "retained": bool(retain), "resource_status": new_status},
        )

    @echo_tool(on_demand=True)
    async def open_browser_ui(
        self,
        frame_index: Optional[int] = None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> dict:
        """Ouvre l'onglet natif Navigateur Web (et positionne optionnellement sur une capture)."""
        chat_id = (__metadata__ or {}).get("chat_id") or "default"
        uid = (__user__ or {}).get("id", "anonymous")
        payload = {"frameIndex": frame_index} if frame_index is not None else {}

        wm = get_window_manager()
        await wm.open_tab(uid, chat_id, "echo-browser", payload)

        events = EchoEvents(__event_emitter__, __event_call__)
        detail_json = json.dumps(
            {"chatId": chat_id, "kind": "echo-browser", "payload": payload}
        ).decode("utf-8")
        await events.emit_execute(
            f"window.dispatchEvent(new CustomEvent('echo:open-tab', {{ detail: {detail_json} }}));"
        )

        return wrap_tool_output(
            text="✅ Onglet Navigateur Web ouvert dans l'interface ECHO.",
            status={"status": "success", "chat_id": chat_id, "payload": payload},
        )
