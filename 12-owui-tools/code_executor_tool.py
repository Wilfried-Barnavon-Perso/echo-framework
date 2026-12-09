# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Code Executor
author: Wilfried BARNAVON
version: 6.42.4.1
description: Composant système interne : ECHO Code Executor (Python, Node.js, Bash & Terminaux Local/SSH/Windows).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.42.4.1: Extension de manage_terminal à mode='windows' (device_id, auto-sélection PC, double verrou 🔒/🔓 et mode='windows' sur worker_list_terminals).
# 6.41.12.1: Extension de manage_terminal(action='write') à 23 touches signal_key, ajout de signal_repeat (1..100) et garde caret.
# 6.38.1.1: Propagation de ui_lang vers _open_and_broadcast_terminal et worker_open_terminal.
# 6.37.0.1: Internationalisation echo_i18n des statuts code_executor et manage_terminal.
# 6.31.0.1: Généralisation wrap_tool_output (-> dict) et error_code PAS sur code_executor/control/manage_terminal.

# ECHO CONFIG NAME : ECHO Code Sandbox

import asyncio
import os
import re
import sys
import uuid
from typing import Any, List, Literal, Optional

sys.path.append("/app/backend/echo_libs")
from echo_constants import (  # noqa: E402
    CODEX_DIR_NAME,
    CODEX_WORKSPACE_SANDBOX,
    DESKTOP_TERMINAL_ALLOWED_MODES,
    ECHO_CANVAS_IDLE_TTL_SEC,
    ECHO_CANVAS_MAX_LIFETIME_SEC,
    ECHO_CANVAS_READY_TIMEOUT_SEC,
    ECHO_CODING_WORKER_BASE_URL,
    ECHO_CODING_WORKER_URL,
    ECHO_DEFAULT_CODE_EXECUTION_TIMEOUT,
    ECHO_MAX_CODE_EXECUTION_TIMEOUT,
    ECHO_MAX_TOOL_TEXT_OUTPUT_CHARS,
    ECHO_SUBAGENT_CONTEXT,
    SANDBOX_LISTEN_MAX_WAIT_SEC,
    TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
    TERMINAL_DEFAULT_READ_LINES,
    TERMINAL_DEFAULT_WAIT_MS,
    TERMINAL_MAX_EXEC_TIMEOUT_SEC,
    is_automation_context,
)
from echo_core import echo_tool, wrap_tool_output  # noqa: E402
from echo_desktop_lib import list_user_desktops  # noqa: E402
from echo_events import EchoEvents  # noqa: E402
import echo_i18n  # noqa: E402
from echo_paths import get_echo_session_path, sanitize_echo_id, scope_subagent_sandbox_path  # noqa: E402
from echo_terminals import (  # noqa: E402
    format_terminal_locked_message,
    worker_close_terminal,
    worker_exec_in_terminal,
    worker_list_terminals,
    worker_open_terminal,
    worker_read_terminal,
    worker_write_terminal,
)
from echo_window_manager import get_window_manager  # noqa: E402


async def _ensure_terminal_tab_open(uid: str, cid: str, sess: dict[str, Any]) -> None:
    """Ouvre ou réactive de façon idempotente l'onglet Terminal dans l'interface utilisateur."""
    wm = get_window_manager()
    payload: dict[str, Any] = {
        "sessionId": sess["id"],
        "name": sess["name"],
        "mode": sess["mode"],
        "accountId": sess.get("account_id") or "",
        "target": sess.get("target") or "",
        "agentLocked": bool(sess.get("agent_locked")),
        "auto": True,
    }
    if sess.get("device_id"):
        payload["deviceId"] = sess["device_id"]
    await wm.open_tab(uid, cid, "terminal", payload)


async def _resolve_windows_target_device(
    uid: str,
    clean_dev: str,
    clean_acc: str,
) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Résout device_id cible pour mode='windows' (auto-sélection si 1 seul PC éligible)."""
    if clean_dev and clean_acc and clean_dev != clean_acc:
        return None, wrap_tool_output(
            text="❌ Conflit entre 'device_id' et 'account_id' pour mode='windows'.",
            status={"status": "error", "error_code": "invalid_arguments"},
        )
    explicit_id = clean_dev or clean_acc
    if explicit_id:
        return explicit_id, None

    desktops = await asyncio.to_thread(list_user_desktops, uid)
    eligible = [
        d for d in desktops
        if d.get("online") and d.get("mode") in DESKTOP_TERMINAL_ALLOWED_MODES
    ]
    if len(eligible) == 1:
        return str(eligible[0]["device_id"]), None

    if len(eligible) > 1:
        lines = [
            f"- `{d.get('device_id')}` ({d.get('name') or 'PC Windows'}, mode `{d.get('mode')}`)"
            for d in eligible
        ]
        return None, wrap_tool_output(
            text=(
                "❌ Plusieurs postes Windows sont en ligne et éligibles. "
                "Préciser 'device_id' parmi :\n" + "\n".join(lines)
            ),
            status={"status": "error", "error_code": "invalid_arguments"},
        )

    if desktops:
        lines = [
            f"- `{d.get('device_id')}` ({d.get('name') or 'PC Windows'} : "
            f"{'en ligne' if d.get('online') else 'hors ligne'}, mode `{d.get('mode')}`)"
            for d in desktops
        ]
        return None, wrap_tool_output(
            text=(
                "❌ Aucun poste Windows en ligne en mode >= `remote_console`. "
                "Appeler `list_desktop_devices` ou vérifier l'état des postes :\n" + "\n".join(lines)
            ),
            status={"status": "error", "error_code": "desktop_offline"},
        )

    return None, wrap_tool_output(
        text=(
            "❌ Aucun poste Windows configuré ou en ligne. "
            "Appeler `list_desktop_devices` pour inspecter les appareils disponibles."
        ),
        status={"status": "error", "error_code": "desktop_offline"},
    )


async def _open_and_broadcast_terminal(
    uid: str,
    cid: str,
    mode: str,
    account_id: Optional[str],
    name: Optional[str],
    msg_id: Optional[str],
    lang: Optional[str] = None,
) -> dict[str, Any]:
    """Ouvre une session terminale PTY via le Worker et diffuse son onglet UI."""
    res = await worker_open_terminal(
        uid,
        cid,
        mode=mode,
        account_id=account_id,
        name=name,
        message_id=msg_id,
        lang=lang,
    )
    if res.get("status") != "success":
        return res
    sess = res["session"]
    await _ensure_terminal_tab_open(uid, cid, sess)
    wm = get_window_manager()
    await wm.broadcast_terminal_state(uid, cid, sess, "opened")
    return {"status": "success", "session": sess}


def _resolve_sandbox_identity(__user__: Optional[dict], __metadata__: Optional[dict]) -> tuple[str, str, str]:
    uid = sanitize_echo_id((__user__ or {}).get("id") or "system", fallback="system")
    cid = sanitize_echo_id((__metadata__ or {}).get("chat_id") or "", fallback="")
    sub_sid = sanitize_echo_id((ECHO_SUBAGENT_CONTEXT.get() or {}).get("sub_sid") or "", fallback="")
    return uid, cid, sub_sid


def _get_sandbox_dir(uid: str, cid: str) -> str:
    codex_dir = get_echo_session_path(uid, cid, CODEX_DIR_NAME)
    return os.path.abspath(os.path.join(codex_dir, CODEX_WORKSPACE_SANDBOX))


def _resolve_sandbox_file_path(uid: str, cid: str, sub_sid: str, file_path: str) -> str:
    sandbox_dir = _get_sandbox_dir(uid, cid)
    return scope_subagent_sandbox_path(
        file_path, sub_sid=sub_sid, sandbox_root=sandbox_dir, for_write=False
    )


def _inspect_sandbox_script(uid: str, cid: str, file_path: str) -> tuple[bool, bool]:
    """Inspecte le script sandbox en lecture confinée et détecte (uses_echo_monitor, calls_daemon)."""
    try:
        sandbox_dir = _get_sandbox_dir(uid, cid)
        effective_path = _resolve_sandbox_file_path(uid, cid, "", file_path)
        rel = str(effective_path or "").lstrip("/\\")
        target_path = os.path.abspath(os.path.join(sandbox_dir, rel))
        if target_path != sandbox_dir and not target_path.startswith(sandbox_dir + os.sep):
            return (False, False)
        if not os.path.isfile(target_path):
            return (False, False)
        with open(target_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        stripped = re.sub(r"(?m)(?:#|//).*$", "", content)
        calls_daemon = ("expose_app(" in stripped)
        return ("echo_monitor" in stripped, calls_daemon)
    except Exception:
        return (False, False)


class Tools:
    def __init__(self):
        pass

    @echo_tool
    async def control_sandbox_execution(
        self,
        action: Literal["status", "listen", "kill"] = "status",
        run_id: Optional[str] = None,
        wait_sec: int = 0,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
    ) -> dict:
        """Contrôle l'état ('status'), écoute les flux stdout/stderr ('listen') ou interrompt ('kill') les processus Sandbox de la session."""
        uid, cid, sub_sid = _resolve_sandbox_identity(__user__, __metadata__)
        if not cid:
            return wrap_tool_output(
                text="❌ Contexte de session manquant (chat_id).",
                status={"status": "error", "error_code": "missing_context"},
            )

        wm = get_window_manager()
        sandbox_base = ECHO_CODING_WORKER_BASE_URL
        clean_rid = sanitize_echo_id(run_id, fallback="") if run_id else ""
        if sub_sid and clean_rid and not wm.is_run_owned_by_subagent(uid, cid, clean_rid, sub_sid):
            return wrap_tool_output(
                text=f"❌ Accès refusé : le processus `{clean_rid}` n'appartient pas au sous-agent `{sub_sid}`.",
                status={"status": "error", "error_code": "access_denied"},
            )

        import httpx
        try:
            if action == "kill":
                if sub_sid and not clean_rid:
                    prefix = f"{uid}:{cid}:"
                    candidate_rids = {
                        k[len(prefix):]
                        for k in list(wm._sandbox_run_owners.keys())
                        if k.startswith(prefix)
                    }
                    owned_rids = sorted(rid for rid in candidate_rids if wm.is_run_owned_by_subagent(uid, cid, rid, sub_sid))
                    if not owned_rids:
                        return wrap_tool_output(
                            text="⚠️ Aucun processus Sandbox actif trouvé pour ce sous-agent.",
                            status={"status": "warning", "reason": "no_active_process"},
                        )
                    killed_rids: list[str] = []
                    pids: list[Any] = []
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        for rid in owned_rids:
                            res = await client.post(
                                f"{sandbox_base}/kill",
                                json={"user_id": uid, "chat_id": cid, "run_id": rid},
                            )
                            data = res.json()
                            if data.get("status") == "killed":
                                killed_rids.extend(data.get("run_ids") or [rid])
                                pids.extend(data.get("pids") or ([data["pid"]] if "pid" in data else []))
                            wm.pop_sandbox_run_owner(uid, cid, rid)
                            wm.clear_sandbox_stream_offsets(uid, cid, rid)
                    if killed_rids:
                        msg = f"Processus Sandbox arrêté (run_id: {', '.join(killed_rids)} | PID: {', '.join(str(p) for p in pids)})."
                        return wrap_tool_output(text=msg, status={"status": "killed", "run_ids": killed_rids, "pids": pids})
                    return wrap_tool_output(
                        text="⚠️ Aucun processus Sandbox actif trouvé pour ce sous-agent.",
                        status={"status": "warning", "reason": "no_active_process"},
                    )

                async with httpx.AsyncClient(timeout=10.0) as client:
                    res = await client.post(
                        f"{sandbox_base}/kill",
                        json={"user_id": uid, "chat_id": cid, "run_id": clean_rid or None},
                    )
                data = res.json()
                wm.pop_sandbox_run_owner(uid, cid, clean_rid or None)
                wm.clear_sandbox_stream_offsets(uid, cid, clean_rid or None)
                if data.get("status") == "killed":
                    pids = data.get("pids") or ([data["pid"]] if "pid" in data else [])
                    rids = data.get("run_ids") or ([clean_rid] if clean_rid else [])
                    msg = f"Processus Sandbox arrêté (run_id: {', '.join(rids) or 'all'} | PID: {', '.join(str(p) for p in pids)})."
                    return wrap_tool_output(text=msg, status={"status": "killed", "run_ids": rids, "pids": pids})
                return wrap_tool_output(
                    text="⚠️ Aucun processus Sandbox actif trouvé pour cette cible.",
                    status={"status": "warning", "reason": "no_active_process"},
                )

            bounded_wait = max(0, min(int(wait_sec or 0), SANDBOX_LISTEN_MAX_WAIT_SEC)) if action == "listen" else 0
            out_off, err_off = wm.get_sandbox_stream_offsets(uid, cid, clean_rid) if (action == "listen" and clean_rid) else (0, 0)

            async with httpx.AsyncClient(timeout=bounded_wait + 10.0) as client:
                if action == "listen" and not clean_rid:
                    list_res = await client.get(f"{sandbox_base}/status", params={"user_id": uid, "chat_id": cid})
                    jobs = list_res.json().get("jobs", [])
                    running = [
                        j for j in jobs
                        if j.get("state") == "running"
                        and wm.is_run_owned_by_subagent(uid, cid, j.get("run_id", ""), sub_sid)
                    ]
                    if len(running) == 1:
                        clean_rid = running[0]["run_id"]
                        out_off, err_off = wm.get_sandbox_stream_offsets(uid, cid, clean_rid)
                    elif not running:
                        return wrap_tool_output(
                            text=(
                                "⚠️ Aucun processus actif à écouter. "
                                "Utiliser action='status' pour lister les run_id terminés."
                            ),
                            status={"status": "warning", "reason": "no_active_process"},
                        )
                    else:
                        rids_str = ", ".join(j["run_id"] for j in running)
                        return wrap_tool_output(
                            text=f"⚠️ Plusieurs processus actifs ({rids_str}). Spécifier le paramètre run_id.",
                            status={"status": "warning", "reason": "multiple_active_processes"},
                        )

                res = await client.get(
                    f"{sandbox_base}/status",
                    params={
                        "user_id": uid,
                        "chat_id": cid,
                        "run_id": clean_rid,
                        "wait_sec": bounded_wait,
                        "stdout_offset": out_off,
                        "stderr_offset": err_off,
                    },
                )
            data = res.json()
            if not clean_rid:
                jobs = data.get("jobs", [])
                if sub_sid:
                    jobs = [j for j in jobs if wm.is_run_owned_by_subagent(uid, cid, j.get("run_id", ""), sub_sid)]
                if not jobs:
                    return wrap_tool_output(
                        text="Aucun processus Sandbox enregistré dans cette session.",
                        status={"status": "success", "jobs": []},
                    )
                lines = [
                    f"- `{j['run_id']}` | Fichier: `{j['file_path']}` | État: **{j['state']}** | PID: {j['pid']} | Durée: {j['elapsed_sec']}s"
                    for j in jobs
                ]
                return wrap_tool_output(
                    text="État des processus Sandbox de la session :\n" + "\n".join(lines),
                    status={"status": "success", "jobs": jobs},
                )

            if data.get("status") == "not_found":
                return wrap_tool_output(
                    text=f"❌ Aucun processus trouvé pour run_id='{clean_rid}'.",
                    status={"status": "error", "error_code": "not_found"},
                )

            new_out_off = int(data.get("stdout_offset", out_off))
            new_err_off = int(data.get("stderr_offset", err_off))
            if data.get("state") == "running":
                if action == "listen":
                    wm.set_sandbox_stream_offsets(uid, cid, clean_rid, new_out_off, new_err_off)
            else:
                wm.clear_sandbox_stream_offsets(uid, cid, clean_rid)
                wm.pop_sandbox_run_owner(uid, cid, clean_rid)

            out_chunk = data.get("stdout_chunk", "")
            err_chunk = data.get("stderr_chunk", "")
            header = (
                f"[Sandbox `{clean_rid}` | Fichier: `{data.get('file_path')}` | "
                f"État: {data.get('state')} | PID: {data.get('pid')} | Durée: {data.get('elapsed_sec')}s]"
            )
            body = out_chunk or "(Aucune nouvelle sortie stdout)"
            if err_chunk:
                body += f"\n⚠️ Stderr:\n{err_chunk}"
            return wrap_tool_output(
                text=f"{header}\n{body}",
                status={
                    "status": "success" if data.get("state") in ("running", "completed") else "error",
                    "run_id": clean_rid,
                    "state": data.get("state"),
                    "pid": data.get("pid"),
                    "exit_code": data.get("exit_code"),
                },
            )
        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur lors du contrôle Sandbox : {str(e)}",
                status={"status": "error", "error_code": "control_error"},
            )

    @echo_tool
    async def code_executor(
        self,
        file_path: str,
        dependencies: Optional[List[str]] = None,
        timeout_sec: int = ECHO_DEFAULT_CODE_EXECUTION_TIMEOUT,
        background: bool = False,
        __user__: Optional[dict] = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None,
        __metadata__: Optional[dict] = None,
    ) -> dict:
        """Exécute un script Python (.py), Node.js (.js) ou Bash (.sh) isolé dans le workspace `sandbox` du Codex en mode synchrone (`background=False`) ou serveur détaché (`background=True`)."""
        dependencies = dependencies or []
        uid, cid, sub_sid = _resolve_sandbox_identity(__user__, __metadata__)
        if not cid:
            return wrap_tool_output(
                text="❌ Contexte de session manquant (chat_id).",
                status={"status": "error", "error_code": "missing_context"},
            )

        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=cid)
        ui_lang = echo_i18n.resolve_backend_lang(
            user_id=None if uid == "system" else uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )

        if timeout_sec > ECHO_MAX_CODE_EXECUTION_TIMEOUT:
            err_msg = f"timeout_sec ({timeout_sec}s) dépasse la limite autorisée ({ECHO_MAX_CODE_EXECUTION_TIMEOUT}s)."
            await events.status(
                echo_i18n.t(
                    "echo.tool.code_executor.timeout_exceeded_status",
                    ui_lang,
                    timeout=timeout_sec,
                    limit=ECHO_MAX_CODE_EXECUTION_TIMEOUT,
                ),
                done=True,
            )
            return wrap_tool_output(
                text=f"❌ {err_msg}",
                status={"status": "error", "error_code": "timeout_exceeded"},
            )

        effective_file_path = _resolve_sandbox_file_path(uid, cid, sub_sid, file_path)
        _, calls_daemon = await asyncio.to_thread(
            _inspect_sandbox_script, uid, cid, effective_file_path
        )
        if not background and calls_daemon:
            return wrap_tool_output(
                text=(
                    f"❌ Blocage prévenu : le script '{file_path}' invoque echo_monitor.expose_app() "
                    "(serveur persistant). L'exécution synchrone (background=False) est interdite "
                    "pour un serveur afin de ne pas bloquer la session. "
                    f"Rappeler code_executor(file_path='{file_path}', background=True)."
                ),
                status={"status": "error", "error_code": "daemon_requires_background"},
            )

        actual_timeout = timeout_sec
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        wm = get_window_manager()
        wm.set_sandbox_run_owner(uid, cid, run_id, sub_sid)
        ext = file_path.split(".")[-1]
        runtime_icon = "🐍" if ext == "py" else "📦" if ext == "js" else "🐚" if ext == "sh" else "⚙️"
        await events.status(
            echo_i18n.t(
                "echo.tool.code_executor.executing_background",
                ui_lang,
                icon=runtime_icon,
                file_path=file_path,
                run_id=run_id,
                timeout=actual_timeout,
            )
            if background
            else echo_i18n.t(
                "echo.tool.code_executor.executing_sync",
                ui_lang,
                icon=runtime_icon,
                file_path=file_path,
                run_id=run_id,
                timeout=actual_timeout,
            )
        )

        try:
            import httpx
            sandbox_base = ECHO_CODING_WORKER_BASE_URL
            callback_token = wm.issue_sandbox_callback_token(uid, cid)
            try:
                async with httpx.AsyncClient(timeout=actual_timeout + 30.0) as client:
                    response = await client.post(
                        ECHO_CODING_WORKER_URL,
                        json={
                            "file_path": effective_file_path,
                            "sub_sid": sub_sid,
                            "dependencies": dependencies,
                            "user_id": uid,
                            "chat_id": cid,
                            "run_id": run_id,
                            "callback_token": callback_token,
                            "timeout": actual_timeout,
                            "max_output_length": ECHO_MAX_TOOL_TEXT_OUTPUT_CHARS,
                            "background": background,
                            "idle_ttl_sec": ECHO_CANVAS_IDLE_TTL_SEC,
                            "max_lifetime_sec": ECHO_CANVAS_MAX_LIFETIME_SEC,
                        },
                    )
            except asyncio.CancelledError:
                try:
                    async with httpx.AsyncClient(timeout=5.0) as kclient:
                        await kclient.post(f"{sandbox_base}/kill", json={"user_id": uid, "chat_id": cid, "run_id": run_id})
                except Exception:
                    pass
                wm.pop_sandbox_run_owner(uid, cid, run_id)
                wm.clear_sandbox_stream_offsets(uid, cid, run_id)
                raise
            except httpx.RequestError:
                wm.pop_sandbox_run_owner(uid, cid, run_id)
                return wrap_tool_output(
                    text="❌ Service Coding Worker injoignable.",
                    status={"status": "error", "error_code": "worker_unreachable"},
                )

            if response.status_code != 200:
                wm.pop_sandbox_run_owner(uid, cid, run_id)
                err_msg = f"Erreur Worker (HTTP {response.status_code})"
                await events.status(
                    echo_i18n.t(
                        "echo.tool.code_executor.worker_http_error",
                        ui_lang,
                        status_code=response.status_code,
                    ),
                    done=True,
                )
                return wrap_tool_output(
                    text=f"❌ {err_msg}",
                    status={
                        "status": "error",
                        "error_code": "worker_http_error",
                        "http_status": response.status_code,
                        "error": err_msg,
                    },
                )

            worker_res = response.json()
            if background and worker_res.get("status") == "running":
                init_out = worker_res.get("output", "")
                wm.set_sandbox_stream_offsets(uid, cid, run_id, len(init_out), 0)

                wdata: dict[str, Any] = {}
                try:
                    async with httpx.AsyncClient(timeout=ECHO_CANVAS_READY_TIMEOUT_SEC + 2.0) as wclient:
                        wres = await wclient.get(
                            f"{sandbox_base}/wait_ready",
                            params={
                                "user_id": uid,
                                "chat_id": cid,
                                "run_id": run_id,
                                "timeout": ECHO_CANVAS_READY_TIMEOUT_SEC,
                            },
                        )
                        if wres.status_code == 200:
                            wdata = wres.json()
                except Exception:
                    wdata = {}

                frames = wdata.get("canvas_frames") or worker_res.get("canvas_frames") or []
                frame_wids: list[str] = []
                for f in frames:
                    if isinstance(f, dict):
                        await wm.broadcast_canvas_frame(
                            user_id=uid,
                            chat_id=cid,
                            frame_data=f,
                            auto_open=True,
                            run_id=run_id,
                            mode=str(f.get("mode") or ""),
                        )
                        fwid = str(f.get("id") or f.get("window_id") or "default")
                        if fwid not in frame_wids:
                            frame_wids.append(fwid)

                job_state = wdata.get("job_state")
                if job_state not in ("running", None):
                    err_status_data: dict[str, Any] = {}
                    try:
                        async with httpx.AsyncClient(timeout=5.0) as st_client:
                            st_res = await st_client.get(
                                f"{sandbox_base}/status",
                                params={"user_id": uid, "chat_id": cid, "run_id": run_id},
                            )
                            if st_res.status_code == 200:
                                err_status_data = st_res.json()
                    except Exception:
                        pass
                    stderr_chunk = err_status_data.get("stderr_chunk", "")
                    stdout_chunk = err_status_data.get("stdout_chunk", "")
                    rc_val = err_status_data.get("exit_code", wdata.get("exit_code"))
                    if frame_wids:
                        await wm.broadcast_canvas_status(
                            uid,
                            cid,
                            frame_wids,
                            server_status=str(job_state),
                            run_id=run_id,
                            exit_code=rc_val,
                        )
                        wm.cleanup_canvas_run(uid, cid, frame_wids, run_id=run_id)
                    wm.pop_sandbox_run_owner(uid, cid, run_id)
                    wm.clear_sandbox_stream_offsets(uid, cid, run_id)

                    if job_state == "completed" and rc_val in (0, None):
                        await events.status(
                            echo_i18n.t(
                                "echo.tool.code_executor.execution_done",
                                ui_lang,
                            ),
                            done=True,
                        )
                        return wrap_tool_output(
                            text=stdout_chunk or init_out,
                            status={
                                "status": "success",
                                "run_id": run_id,
                                "state": "completed",
                                "exit_code": rc_val,
                                "pid": worker_res.get("pid"),
                                "window_ids": frame_wids,
                            },
                        )

                    await events.status(
                        echo_i18n.t(
                            "echo.tool.code_executor.startup_failed",
                            ui_lang,
                            run_id=run_id,
                        ),
                        done=True,
                    )
                    err_parts = [
                        f"❌ Échec du processus Sandbox au démarrage (`run_id`: `{run_id}`, "
                        f"`state`: `{job_state}`, `exit_code`: `{rc_val}`)."
                    ]
                    if stderr_chunk:
                        err_parts.append(f"Stderr :\n{stderr_chunk}")
                    if stdout_chunk:
                        err_parts.append(f"Stdout :\n{stdout_chunk}")
                    return wrap_tool_output(
                        text="\n\n".join(err_parts),
                        status={
                            "status": "error",
                            "run_id": run_id,
                            "state": job_state,
                            "exit_code": rc_val,
                            "pid": worker_res.get("pid"),
                        },
                    )

                ready_wids = [str(w) for w in (wdata.get("ready_windows") or []) if w]
                wids_list = frame_wids or ready_wids
                ui_ready = bool(wdata.get("ui_ready", worker_res.get("ui_ready", False)))
                await events.status(
                    echo_i18n.t(
                        "echo.tool.code_executor.background_active",
                        ui_lang,
                        run_id=run_id,
                    ),
                    done=True,
                )
                msg = (
                    f"Processus Sandbox démarré en arrière-plan (`run_id`: `{run_id}`, `pid`: `{worker_res.get('pid')}`).\n"
                    f"Utiliser `control_sandbox_execution(action='listen'|'status'|'kill', run_id='{run_id}')` pour superviser."
                )
                if init_out:
                    msg += f"\n\nSortie initiale :\n{init_out}"
                return wrap_tool_output(
                    text=msg,
                    status={
                        "status": "running",
                        "run_id": run_id,
                        "pid": worker_res.get("pid"),
                        "ui_ready": ui_ready,
                        "window_ids": wids_list,
                        "idle_ttl_sec": ECHO_CANVAS_IDLE_TTL_SEC,
                    },
                )

            w_status = worker_res.get("status", "success")
            exit_code = worker_res.get("exit_code")
            server_status = "completed" if exit_code == 0 and w_status == "success" else str(worker_res.get("state") or "error")
            text_out = worker_res.get("output", "")
            frames = worker_res.get("canvas_frames") or []
            post_display_wids: list[str] = []
            for f in frames:
                if isinstance(f, dict):
                    try:
                        await wm.broadcast_canvas_frame(
                            user_id=uid,
                            chat_id=cid,
                            frame_data=f,
                            auto_open=True,
                            run_id=run_id,
                            mode=str(f.get("mode") or ""),
                        )
                        p_wid = str(f.get("id") or f.get("window_id") or "default")
                        if p_wid not in post_display_wids:
                            post_display_wids.append(p_wid)
                    except Exception as e:
                        text_out += f"\n[Erreur Système Monitor: {str(e)}]"
            if post_display_wids:
                try:
                    await wm.broadcast_canvas_status(
                        uid,
                        cid,
                        post_display_wids,
                        server_status=server_status,
                        run_id=run_id,
                        exit_code=exit_code,
                    )
                except Exception:
                    pass
                wm.cleanup_canvas_run(uid, cid, post_display_wids, run_id=run_id)
                s_pluriel = "s" if len(post_display_wids) > 1 else ""
                text_out += f"\n[Système: ECHO Monitor a transmis {len(post_display_wids)} vue{s_pluriel} au navigateur.]"

            wm.pop_sandbox_run_owner(uid, cid, run_id)
            wm.clear_sandbox_stream_offsets(uid, cid, run_id)

            if worker_res.get("error"):
                text_out += f"\n\n⚠️ Erreur d'exécution :\n{worker_res['error']}"

            echo_status: dict[str, Any] = {
                "status": w_status,
                "run_id": run_id,
                "pid": worker_res.get("pid"),
            }
            if worker_res.get("error"):
                echo_status["error"] = worker_res["error"]

            await events.status(
                echo_i18n.t("echo.tool.code_executor.execution_done", ui_lang),
                done=True,
            )
            return wrap_tool_output(text=text_out, status=echo_status)
        except Exception as e:
            wm.pop_sandbox_run_owner(uid, cid, run_id)
            wm.clear_sandbox_stream_offsets(uid, cid, run_id)
            return wrap_tool_output(
                text=f"❌ Erreur Client: {str(e)}",
                status={"status": "error", "error_code": "execution_error"},
            )

    @echo_tool
    async def manage_terminal(
        self,
        action: Literal["exec", "open", "list", "read", "write", "close"],
        mode: Optional[Literal["local", "ssh", "windows"]] = None,
        account_id: Optional[str] = None,
        device_id: Optional[str] = None,
        session_id: Optional[str] = None,
        name: Optional[str] = None,
        command: Optional[str] = None,
        signal_key: Optional[Literal["ctrl_a", "ctrl_c", "ctrl_d", "ctrl_e", "ctrl_l", "ctrl_r", "ctrl_u", "ctrl_z", "enter", "tab", "shift_tab", "esc", "backspace", "up", "down", "right", "left", "home", "end", "page_up", "page_down", "delete", "insert"]] = None,
        signal_repeat: int = 1,
        append_newline: bool = True,
        tail_lines: int = TERMINAL_DEFAULT_READ_LINES,
        wait_ms: int = TERMINAL_DEFAULT_WAIT_MS,
        timeout_sec: int = TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
        __user__: Optional[dict] = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None,
        __metadata__: Optional[dict] = None,
    ) -> dict | str:
        """Pilote les sessions terminales interactives visibles dans l'interface (locales, SSH et Windows PTY) et y exécute des commandes."""
        uid, cid, _ = _resolve_sandbox_identity(__user__, __metadata__)
        if not cid:
            return wrap_tool_output(
                text="❌ Contexte de session manquant (chat_id).",
                status={"status": "error", "error_code": "missing_context"},
            )

        events = EchoEvents(__event_emitter__, __event_call__, user_id=uid, chat_id=cid)
        ui_lang = echo_i18n.resolve_backend_lang(
            user_id=None if uid == "system" else uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        clean_acc = (account_id or "").strip()
        clean_dev = (device_id or "").strip()
        clean_sid = (session_id or "").strip()
        clean_name = (name or "").strip() or None

        if action in ("open", "exec") and is_automation_context(__metadata__):
            return wrap_tool_output(
                text="❌ Action refusée : l'ouverture ou l'utilisation d'un terminal interactif visible est interdite en contexte headless/automatisé.",
                status={"status": "error", "error_code": "headless_forbidden"},
            )

        if action == "exec":
            clean_cmd = (command or "").strip()
            if not clean_cmd:
                return wrap_tool_output(
                    text="❌ Le paramètre 'command' est obligatoire pour action='exec'.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if not (1 <= timeout_sec <= TERMINAL_MAX_EXEC_TIMEOUT_SEC):
                return wrap_tool_output(
                    text=f"❌ timeout_sec ({timeout_sec}s) doit être compris entre 1 et {TERMINAL_MAX_EXEC_TIMEOUT_SEC}s.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )

            if clean_sid:
                list_res = await worker_list_terminals(uid, cid)
                if list_res.get("status") != "success":
                    err_msg = list_res.get("error") or "Erreur liste terminaux."
                    list_err: dict[str, Any] = {"status": "error", "error": err_msg}
                    if list_res.get("error_code"):
                        list_err["error_code"] = list_res["error_code"]
                    return wrap_tool_output(text=err_msg, status=list_err)

                sess = next(
                    (
                        s for s in (list_res.get("items") or [])
                        if s.get("id") == clean_sid and s.get("alive", True)
                    ),
                    None,
                )
                if sess is None:
                    return wrap_tool_output(
                        text=f"❌ Session terminale '{clean_sid}' introuvable ou terminée dans cette conversation.",
                        status={"status": "error", "error_code": "not_found", "session_id": clean_sid},
                    )
                if mode is not None and mode.strip().lower() != sess.get("mode"):
                    return wrap_tool_output(
                        text=(
                            f"❌ Le paramètre mode='{mode}' contredit le mode "
                            f"'{sess.get('mode')}' de la session '{clean_sid}'."
                        ),
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )
                target_check = clean_dev or clean_acc
                if (
                    target_check
                    and target_check != (sess.get("account_id") or "")
                    and target_check != (sess.get("device_id") or "")
                ):
                    return wrap_tool_output(
                        text=f"❌ Le paramètre cible '{target_check}' ne correspond pas à la session '{clean_sid}'.",
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )
                await _ensure_terminal_tab_open(uid, cid, sess)
                opened_auto = False
            else:
                if mode is not None:
                    eff_mode = mode.strip().lower()
                elif clean_dev:
                    eff_mode = "windows"
                elif clean_acc:
                    eff_mode = "ssh"
                else:
                    eff_mode = "local"
                if eff_mode not in ("local", "ssh", "windows"):
                    return wrap_tool_output(
                        text=f"❌ Mode terminal invalide : '{mode}' (attendu 'local', 'ssh' ou 'windows').",
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )
                if eff_mode == "local" and (clean_acc or clean_dev):
                    return wrap_tool_output(
                        text="❌ Les paramètres 'account_id' et 'device_id' sont interdits lorsque mode='local'.",
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )
                if eff_mode == "ssh" and clean_dev:
                    return wrap_tool_output(
                        text="❌ Le paramètre 'device_id' est réservé à mode='windows'.",
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )
                if eff_mode == "ssh" and not clean_acc:
                    return wrap_tool_output(
                        text=(
                            "❌ Le paramètre 'account_id' est obligatoire lorsque mode='ssh'. "
                            "Le Modèle DOIT appeler list_identities(service='ssh') pour identifier une cible configurée."
                        ),
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )
                target_acc = clean_acc
                if eff_mode == "windows":
                    resolved_dev, dev_err = await _resolve_windows_target_device(uid, clean_dev, clean_acc)
                    if dev_err is not None:
                        return dev_err
                    target_acc = resolved_dev or ""

                list_res = await (
                    worker_list_terminals(uid, cid, mode="windows")
                    if eff_mode == "windows"
                    else worker_list_terminals(uid, cid)
                )
                if list_res.get("status") != "success":
                    err_msg = list_res.get("error") or "Erreur liste terminaux."
                    list_err = {"status": "error", "error": err_msg}
                    if list_res.get("error_code"):
                        list_err["error_code"] = list_res["error_code"]
                    return wrap_tool_output(text=err_msg, status=list_err)

                live_items = [s for s in (list_res.get("items") or []) if s.get("alive", True)]
                if eff_mode == "local":
                    matched = next(
                        (s for s in live_items if s.get("mode") == "local" and not s.get("agent_locked")),
                        None,
                    ) or next((s for s in live_items if s.get("mode") == "local"), None)
                else:
                    matched = next(
                        (
                            s for s in live_items
                            if s.get("mode") == eff_mode and s.get("account_id") == target_acc and not s.get("agent_locked")
                        ),
                        None,
                    ) or next(
                        (s for s in live_items if s.get("mode") == eff_mode and s.get("account_id") == target_acc),
                        None,
                    )

                if matched is not None:
                    sess = matched
                    opened_auto = False
                    await _ensure_terminal_tab_open(uid, cid, sess)
                else:
                    opened_auto = True
                    msg_id = str((__metadata__ or {}).get("message_id") or "").strip() or None
                    await events.status(
                        echo_i18n.t(
                            "echo.tool.code_executor.terminal_auto_opening",
                            ui_lang,
                            mode=eff_mode,
                        )
                    )
                    open_res = await _open_and_broadcast_terminal(
                        uid,
                        cid,
                        eff_mode,
                        target_acc or None,
                        clean_name,
                        msg_id,
                        lang=ui_lang,
                    )
                    if open_res.get("status") != "success":
                        err_msg = open_res.get("error") or "Erreur ouverture terminal."
                        await events.status(
                            open_res.get("error")
                            or echo_i18n.t(
                                "echo.tool.code_executor.terminal_open_error",
                                ui_lang,
                            ),
                            done=True,
                        )
                        open_err: dict[str, Any] = {"status": "error", "error": err_msg}
                        if open_res.get("error_code"):
                            open_err["error_code"] = open_res["error_code"]
                        return wrap_tool_output(text=err_msg, status=open_err)
                    sess = open_res["session"]

            if sess.get("agent_locked"):
                lock_msg = format_terminal_locked_message(sess.get("name") or sess["id"], sess["id"])
                mode_lbl = (
                    "Windows"
                    if sess.get("mode") == "windows"
                    else ("SSH" if sess.get("mode") == "ssh" else "locale")
                )
                out_msg = (
                    f"🖥️ Session terminale {mode_lbl} '{sess['name']}' (`{sess['id']}`) ouverte dans l'interface "
                    f"sur `{sess.get('target') or ''}`.\n{lock_msg}"
                    if opened_auto
                    else lock_msg
                )
                await events.status(
                    echo_i18n.t(
                        "echo.tool.code_executor.terminal_readonly_locked",
                        ui_lang,
                    ),
                    done=True,
                )
                return wrap_tool_output(
                    text=out_msg,
                    status={
                        "status": "error",
                        "error_code": "terminal_locked",
                        "session_id": sess["id"],
                        "name": sess["name"],
                        "mode": sess["mode"],
                        "target": sess.get("target") or "",
                        "agent_locked": True,
                        "opened_automatically": opened_auto,
                        "error": lock_msg,
                    },
                )

            await events.status(
                echo_i18n.t(
                    "echo.tool.code_executor.terminal_executing",
                    ui_lang,
                    name=sess["name"],
                    session_id=sess["id"],
                )
            )
            exec_res = await worker_exec_in_terminal(uid, cid, sess["id"], clean_cmd, timeout_sec=timeout_sec)
            if exec_res.get("error_code") == "terminal_locked":
                lock_msg = format_terminal_locked_message(sess.get("name") or sess["id"], sess["id"])
                await events.status(
                    echo_i18n.t(
                        "echo.tool.code_executor.terminal_readonly_locked",
                        ui_lang,
                    ),
                    done=True,
                )
                return wrap_tool_output(
                    text=lock_msg,
                    status={
                        "status": "error",
                        "error_code": "terminal_locked",
                        "session_id": sess["id"],
                        "name": sess["name"],
                        "mode": sess["mode"],
                        "target": sess.get("target") or "",
                        "agent_locked": True,
                        "opened_automatically": opened_auto,
                        "error": lock_msg,
                    },
                )

            exit_code = exec_res.get("exit_code", -1)
            out_text = exec_res.get("output") or ""
            err_text = exec_res.get("error") or ""
            if exec_res.get("status") != "success":
                full_text = (
                    f"{out_text}\n\n⚠️ {err_text}".strip()
                    if (out_text and err_text)
                    else (out_text or err_text or f"❌ Échec d'exécution (code {exit_code}).")
                )
                await events.status(
                    echo_i18n.t(
                        "echo.tool.code_executor.terminal_exec_failed",
                        ui_lang,
                        name=sess["name"],
                        exit_code=exit_code,
                    ),
                    done=True,
                )
                return wrap_tool_output(
                    text=full_text,
                    status={
                        "status": "error",
                        "error_code": exec_res.get("error_code") or "execution_failed",
                        "session_id": sess["id"],
                        "name": sess["name"],
                        "mode": sess["mode"],
                        "target": sess.get("target") or "",
                        "exit_code": exit_code,
                        "opened_automatically": opened_auto,
                        "error": err_text or f"Exit code {exit_code}",
                    },
                )

            await events.status(
                echo_i18n.t(
                    "echo.tool.code_executor.terminal_exec_done",
                    ui_lang,
                    name=sess["name"],
                ),
                done=True,
            )
            return wrap_tool_output(
                text=out_text if out_text else "(Commande exécutée avec succès, aucune sortie)",
                status={
                    "status": "success",
                    "session_id": sess["id"],
                    "name": sess["name"],
                    "mode": sess["mode"],
                    "target": sess.get("target") or "",
                    "exit_code": 0,
                    "opened_automatically": opened_auto,
                },
            )

        if action == "open":
            if mode is not None:
                eff_mode = mode.strip().lower()
            elif clean_dev:
                eff_mode = "windows"
            elif clean_acc:
                eff_mode = "ssh"
            else:
                eff_mode = "local"
            if eff_mode not in ("local", "ssh", "windows"):
                return wrap_tool_output(
                    text=f"❌ Mode terminal invalide : '{mode}' (attendu 'local', 'ssh' ou 'windows').",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if eff_mode == "local" and (clean_acc or clean_dev):
                return wrap_tool_output(
                    text="❌ Les paramètres 'account_id' et 'device_id' sont interdits lorsque mode='local'.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if eff_mode == "ssh" and clean_dev:
                return wrap_tool_output(
                    text="❌ Le paramètre 'device_id' est réservé à mode='windows'.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if eff_mode == "ssh" and not clean_acc:
                return wrap_tool_output(
                    text=(
                        "❌ Le paramètre 'account_id' est obligatoire lorsque mode='ssh'. "
                        "Le Modèle DOIT appeler list_identities(service='ssh') pour identifier une cible configurée."
                    ),
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            target_acc = clean_acc
            if eff_mode == "windows":
                resolved_dev, dev_err = await _resolve_windows_target_device(uid, clean_dev, clean_acc)
                if dev_err is not None:
                    return dev_err
                target_acc = resolved_dev or ""

            msg_id = str((__metadata__ or {}).get("message_id") or "").strip() or None
            await events.status(
                echo_i18n.t(
                    "echo.tool.code_executor.terminal_opening",
                    ui_lang,
                    mode=eff_mode,
                )
            )
            open_res = await _open_and_broadcast_terminal(
                uid,
                cid,
                eff_mode,
                target_acc or None,
                clean_name,
                msg_id,
                lang=ui_lang,
            )
            if open_res.get("status") != "success":
                err_msg = open_res.get("error") or "Erreur ouverture terminal."
                await events.status(
                    open_res.get("error")
                    or echo_i18n.t(
                        "echo.tool.code_executor.terminal_open_error", ui_lang
                    ),
                    done=True,
                )
                open_err = {"status": "error", "error": err_msg}
                if open_res.get("error_code"):
                    open_err["error_code"] = open_res["error_code"]
                return wrap_tool_output(text=err_msg, status=open_err)

            sess = open_res["session"]
            if sess.get("mode") in ("ssh", "windows"):
                mode_lbl = "Windows" if sess.get("mode") == "windows" else "SSH"
                msg_text = (
                    f"🖥️ Session terminale {mode_lbl} '{sess['name']}' (`{sess['id']}`) ouverte sur `{sess.get('target') or ''}`.\n"
                    "🔒 Session ouverte verrouillée en lecture seule par défaut : "
                    "L'Utilisateur peut la déverrouiller dans l'interface si une interaction d'écriture par le Modèle est requise."
                )
            else:
                msg_text = (
                    f"🖥️ Session terminale locale '{sess['name']}' (`{sess['id']}`) "
                    f"ouverte sur `{sess.get('target') or 'local:/sandbox'}` (🔓 déverrouillée)."
                )
            await events.status(
                echo_i18n.t(
                    "echo.tool.code_executor.terminal_opened",
                    ui_lang,
                    name=sess["name"],
                ),
                done=True,
            )
            return wrap_tool_output(text=msg_text, status={"status": "success", "session": sess})

        if action == "list":
            res = await worker_list_terminals(uid, cid)
            if res.get("status") != "success":
                err_msg = res.get("error") or "Erreur liste terminaux."
                list_err: dict[str, Any] = {"status": "error", "error": err_msg, "items": [], "count": 0}
                if res.get("error_code"):
                    list_err["error_code"] = res["error_code"]
                return wrap_tool_output(text=err_msg, status=list_err)
            items = res.get("items") or []
            active_count = sum(1 for item in items if item.get("alive", True))
            dead_count = len(items) - active_count
            if not items:
                text_out = "Aucune session terminale active dans cette conversation."
            else:
                header = f"**{active_count} session(s) terminale(s) active(s)**"
                if dead_count > 0:
                    header += f" *(+ {dead_count} terminée(s) récemment)*"
                lines = [f"{header}\n"]
                lines.append("| ID | Nom | Mode | Cible | État | Verrou agent |")
                lines.append("|---|---|---|---|---|---|")
                for item in items:
                    lock_lbl = "🔒 Verrouillé" if item.get("agent_locked") else "🔓 Déverrouillé"
                    alive_lbl = "Actif" if item.get("alive", True) else "Terminé"
                    lines.append(
                        f"| `{item.get('id', '')}` | {item.get('name', '')} | {item.get('mode', '')} "
                        f"| `{item.get('target', '')}` | {alive_lbl} | {lock_lbl} |"
                    )
                text_out = "\n".join(lines)
            return wrap_tool_output(
                text=text_out,
                status={
                    "status": "success",
                    "count": active_count,
                    "active_count": active_count,
                    "total_retained": len(items),
                    "items": items,
                },
            )

        if action == "read":
            if not clean_sid:
                return wrap_tool_output(
                    text="❌ Le paramètre 'session_id' est obligatoire pour action='read'.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            res = await worker_read_terminal(clean_sid, tail_lines=tail_lines)
            if res.get("status") != "success":
                return wrap_tool_output(text=res.get("error") or "Erreur lecture terminal.", status=res)
            text_out = res.get("text") or ""
            return wrap_tool_output(
                text=text_out if text_out else "(Buffer terminal vide)",
                status={
                    "status": "success",
                    "session": res.get("session") or {},
                    "cursor": res.get("cursor", 0),
                    "truncated": bool(res.get("truncated")),
                    "total_buffered_bytes": res.get("total_buffered_bytes", 0),
                },
            )

        if action == "write":
            if not clean_sid or ((command is None or command == "") and signal_key is None):
                return wrap_tool_output(
                    text="❌ Les paramètres 'session_id' et ('command' ou 'signal_key') sont obligatoires pour action='write'.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if isinstance(signal_repeat, bool):
                return wrap_tool_output(
                    text="❌ Le paramètre 'signal_repeat' doit être un entier entre 1 et 100.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            try:
                repeat_val = int(signal_repeat)
            except (TypeError, ValueError):
                return wrap_tool_output(
                    text="❌ Le paramètre 'signal_repeat' doit être un entier entre 1 et 100.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if not (1 <= repeat_val <= 100):
                return wrap_tool_output(
                    text="❌ Le paramètre 'signal_repeat' doit être compris entre 1 et 100.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            if command and re.fullmatch(r"\^[A-Za-z@\[\\\]^_?]", command.strip()):
                return wrap_tool_output(
                    text="❌ Notation caret interdite dans command : utiliser signal_key (ex: '^C' → 'ctrl_c', '^M' → 'enter', '^[' → 'esc', '^D' → 'ctrl_d', '^Z' → 'ctrl_z', '^L' → 'ctrl_l').",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            res = await worker_write_terminal(
                clean_sid,
                input_text=command,
                actor="agent",
                append_newline=append_newline,
                signal=signal_key,
                signal_repeat=repeat_val,
                wait_ms=wait_ms,
            )
            if res.get("error_code") == "terminal_locked":
                sess_name = str(res.get("name") or clean_sid)
                sid = str(res.get("session_id") or clean_sid)
                return wrap_tool_output(
                    text=format_terminal_locked_message(sess_name, sid),
                    status={
                        "status": "error",
                        "error_code": "terminal_locked",
                        "session_id": sid,
                        "name": sess_name,
                        "agent_locked": True,
                    },
                )
            if res.get("status") != "success":
                return wrap_tool_output(text=res.get("error") or "Erreur écriture terminal.", status=res)
            text_out = res.get("text") or ""
            return wrap_tool_output(
                text=text_out if text_out else "(Entrée transmise, aucune nouvelle sortie)",
                status={
                    "status": "success",
                    "session": res.get("session") or {},
                    "cursor": res.get("cursor", 0),
                    "truncated": bool(res.get("truncated")),
                },
            )

        if action == "close":
            if not clean_sid:
                return wrap_tool_output(
                    text="❌ Le paramètre 'session_id' est obligatoire pour action='close'.",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )
            res = await worker_close_terminal(uid, cid, clean_sid, actor="agent")
            if res.get("error_code") == "terminal_locked":
                sess_name = str(res.get("name") or clean_sid)
                sid = str(res.get("session_id") or clean_sid)
                return wrap_tool_output(
                    text=format_terminal_locked_message(sess_name, sid),
                    status={
                        "status": "error",
                        "error_code": "terminal_locked",
                        "session_id": sid,
                        "name": sess_name,
                        "agent_locked": True,
                    },
                )
            if res.get("status") == "error":
                return wrap_tool_output(text=res.get("error") or "Erreur fermeture terminal.", status=res)
            wm = get_window_manager()
            await wm.broadcast_terminal_state(uid, cid, {"id": clean_sid}, "closed")
            return wrap_tool_output(
                text=f"🛑 Session terminale `{clean_sid}` fermée.",
                status={
                    "status": "terminated",
                    "id": clean_sid,
                    "already_closed": bool(res.get("already_closed")),
                },
            )

        return wrap_tool_output(
            text=f"❌ Action terminale invalide : '{action}'.",
            status={"status": "error", "error_code": "invalid_arguments"},
        )
