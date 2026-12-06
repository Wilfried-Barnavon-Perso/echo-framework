# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Resource Registry
author: Wilfried BARNAVON
version: 6.31.3.1
description: Composant système interne : ECHO Resource Registry.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.31.3.1: Réconciliation des terminaux SSH (TERMINAL_SESSION_PREFIX_SSH) en plus des locaux lors d'un appel query_registry par resource_id.
# 6.31.0.1: Généralisation wrap_tool_output (-> dict) et error_code dans query_registry.
# 6.24.6.1: Prise en charge de resource_type="terminal" avec réconciliation via reconcile_chat_terminals_registry et formatage des métadonnées dans _format_resource_detail.
# 6.13.1.1: Affichage des métadonnées clip vidéo MP4 dans _format_resource_detail pour resource_type="browserview".
# 6.6.5.1: Prise en charge de resource_type="browserview" et affichage de ses métadonnées dans _format_resource_detail.

# ECHO CONFIG NAME : ECHO Registry

import sys
from typing import Optional, Any, Literal

sys.path.append("/app/backend/echo_libs")
from echo_constants import TERMINAL_SESSION_PREFIX_LOCAL, TERMINAL_SESSION_PREFIX_SSH
from echo_core import echo_tool, EchoCompactionEngine, wrap_tool_output
from echo_session_gc import resource_provenance
from echo_state_manager import EchoStateManager
from echo_terminals import reconcile_chat_terminals_registry

PROVENANCE_LABELS = {
    "active": "branche active",
    "hors_branche": "hors branche active (production conservée)",
    "inconnue": "inconnue",
}




class Tools:
    def __init__(self):
        pass

    @echo_tool
    async def query_registry(
        self,
        # [MAINTENANCE_AI] Avertissement: Toujours mettre à jour ces Literal en cas d'évolution du Registre V2.
        resource_type: Optional[Literal["codex", "plan", "generated", "media", "binary", "weburl", "n8n_workflow", "n8n_template", "browserview", "terminal"]] = None,
        status: Optional[str] = None,
        search_term: str = None,
        resource_id: str = None,
        workspace: Optional[Literal["main", "plans", "generated"]] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> dict:
        """Consulte l'état des ressources du Registre Unifié (fichiers, Codex, plans, médias générés, workflows N8N, URLs, navigateurs et terminaux)."""
        uid = __user__.get("id", "anonymous") if __user__ else "anonymous"
        cid = (__metadata__ or {}).get("chat_id")

        if not cid:
            return wrap_tool_output(
                text="❌ Contexte manquant (chat_id).",
                status={"status": "error", "error_code": "missing_chat_id"},
            )

        # Validation Stricte centralisée
        if status and resource_type:
            from echo_constants import RESOURCE_STATUS_MAP
            valid_statuses = RESOURCE_STATUS_MAP.get(resource_type, None)

            # Cas 1 : Le type est purement statique (pas de statut admis)
            if valid_statuses == []:
                return wrap_tool_output(
                    text=(
                        f"❌ [INTERRUPTION] Le type '{resource_type}' est statique et ne gère AUCUN statut. "
                        "Retirez l'argument 'status'."
                    ),
                    status={"status": "error", "error_code": "static_resource_type"},
                )

            # Cas 2 : Le statut fourni n'existe pas pour ce type
            if valid_statuses and status not in valid_statuses:
                return wrap_tool_output(
                    text=(
                        f"❌ [INTERRUPTION] Mismatch type/status. Pour '{resource_type}', "
                        f"les statuts autorisés sont : {valid_statuses}."
                    ),
                    status={"status": "error", "error_code": "invalid_status_for_type"},
                )

        session_state = EchoStateManager(user_id=uid, chat_id=cid)
        global_state = EchoStateManager(user_id=uid)
        if (
            resource_id
            and str(resource_id).startswith((TERMINAL_SESSION_PREFIX_LOCAL, TERMINAL_SESSION_PREFIX_SSH))
        ) or (
            not resource_id and not workspace and resource_type in (None, "terminal")
        ):
            try:
                await reconcile_chat_terminals_registry(uid, cid)
            except Exception:
                pass
        active_ids = set(await EchoCompactionEngine.load_active_branch_ids(cid))

        # Mode détail : une ressource spécifique par ID
        if resource_id:
            resource = session_state.get_resource(resource_id)
            if resource:
                if resource.get("resource_type") != "n8n_template":
                    resource["provenance"] = resource_provenance(resource, active_ids)
            else:
                resource = global_state.get_resource(resource_id)
            if not resource:
                return wrap_tool_output(
                    text=f"❌ Ressource `{resource_id}` introuvable.",
                    status={"status": "error", "error_code": "resource_not_found"},
                )
            return wrap_tool_output(
                text=self._format_resource_detail(resource),
                status={"status": "success", "resource_id": resource_id},
            )

        # Mode liste : filtres combinés avec fusion session + global
        resources = []
        if resource_type in [None, "n8n_template"] and not workspace:
            resources.extend(global_state.get_resources(resource_type="n8n_template", status=status, search=search_term))
            
        if resource_type != "n8n_template":
            if resource_type == "n8n_workflow" and status == "deployed":
                all_wfs = session_state.get_resources(resource_type=resource_type, search=search_term, workspace=workspace)
                sess_res = [r for r in all_wfs if r.get("status", "").startswith("deployed_as_")]
            else:
                sess_res = session_state.get_resources(resource_type=resource_type, status=status, search=search_term, workspace=workspace)
            for r in sess_res:
                r["provenance"] = resource_provenance(r, active_ids)
            resources.extend(sess_res)

        if not resources:
            filters = []
            if resource_type:
                filters.append(f"type={resource_type}")
            if status:
                filters.append(f"status={status}")
            if workspace:
                filters.append(f"workspace={workspace}")
            if search_term:
                filters.append(f"search={search_term}")
            filter_str = ", ".join(filters) if filters else "aucun filtre"
            return wrap_tool_output(
                text=f"Aucune ressource trouvée ({filter_str}).",
                status={"status": "success", "count": 0},
            )

        # Formatage en tableau compact
        lines = [f"**{len(resources)} ressource(s) trouvée(s)**\n"]
        lines.append("| ID | Nom | Type | Statut | Localisation | MIME | Provenance |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in resources:
            loc = r.get("storage_path") or "—"
            prov_lbl = PROVENANCE_LABELS.get(r.get("provenance"), "—") if r.get("provenance") else "—"
            lines.append(
                f"| `{r['id']}` | {r['name'][:60]} | {r['resource_type']} | {r['status']} | `{loc}` | {r.get('mime') or '—'} | {prov_lbl} |"
            )

        return wrap_tool_output(
            text="\n".join(lines),
            status={"status": "success", "count": len(resources)},
        )

    @staticmethod
    def _format_resource_detail(r: dict) -> str:
        """Formate les détails complets d'une ressource."""
        lines = [f"### Ressource `{r['id']}`\n"]
        lines.append(f"- **Nom** : {r['name']}")
        lines.append(f"- **Type** : {r['resource_type']}")
        lines.append(f"- **Statut** : {r['status']}")
        if r.get("mime"): lines.append(f"- **MIME** : {r['mime']}")
        if r.get("storage_path"): lines.append(f"- **Chemin** : `{r['storage_path']}`")
        if r.get("git_tracked"): lines.append("- **Git** : ✅ Versionné")
        if r.get("message_id"): lines.append(f"- **Message** : `{r['message_id']}`")
        if r.get("provenance"):
            prov_lbl = PROVENANCE_LABELS.get(r["provenance"], r["provenance"])
            lines.append(f"- **Provenance** : {prov_lbl}")

        # Métadonnées Plan
        if r["resource_type"] == "plan":
            if r.get("plan_goal"):
                lines.append(f"- **Objectif** : {r['plan_goal']}")
            if r.get("author_model"):
                lines.append(f"- **Modèle** : {r['author_model']}")
            if r.get("last_commit"):
                lines.append(f"- **Dernier commit** : `{r['last_commit']}`")
            if r.get("commit_msg"):
                lines.append(f"- **Message** : {r['commit_msg']}")

        # Métadonnées Codex / Generated
        if r["resource_type"] in ("codex", "generated"):
            if r.get("language"):
                lines.append(f"- **Langage** : {r['language']}")
            if r.get("lines") is not None:
                lines.append(f"- **Lignes** : {r['lines']}")
            if r.get("author_model"):
                lines.append(f"- **Modèle** : {r['author_model']}")
            if r.get("last_commit"):
                lines.append(f"- **Dernier commit** : `{r['last_commit']}`")
            if r.get("commit_msg"):
                lines.append(f"- **Message** : {r['commit_msg']}")

        # Métadonnées BrowserView
        if r["resource_type"] == "browserview":
            meta = r.get("metadata") or {}
            if isinstance(meta, str):
                try:
                    import json as _std_json
                    meta = _std_json.loads(meta)
                except Exception:
                    meta = {}
            if isinstance(meta, dict):
                if meta.get("session_id"):
                    lines.append(f"- **Session Navigateur** : `{meta['session_id']}`")
                if meta.get("url"):
                    lines.append(f"- **URL** : {meta['url']}")
                if meta.get("action"):
                    lines.append(f"- **Action** : `{meta['action']}`")
                if meta.get("clip_filename"):
                    lines.append(
                        f"- **Clip vidéo** : `{meta['clip_filename']}` ({float(meta.get('clip_duration_ms') or 0)/1000.0:.1f} s, {float(meta.get('clip_size_bytes') or 0)/1024.0:.0f} Ko)"
                    )
                lines.append(f"- **Conservée** : {'Oui' if (r.get('status') == 'retained' or meta.get('retained')) else 'Non (éphémère)'}")

        # Métadonnées Terminal
        if r["resource_type"] == "terminal":
            meta = r.get("metadata") or {}
            if isinstance(meta, str):
                try:
                    import json as _std_json
                    meta = _std_json.loads(meta)
                except Exception:
                    meta = {}
            if isinstance(meta, dict):
                mode = str(meta.get("mode") or "local")
                lines.append(f"- **Mode** : `{mode}`")
                if mode == "ssh" and meta.get("account_id"):
                    lines.append(f"- **Compte SSH** : `{meta['account_id']}`")
                if meta.get("target"):
                    lines.append(f"- **Cible** : `{meta['target']}`")
                lock_label = (
                    "🔒 Verrouillé (lecture seule)"
                    if meta.get("agent_locked")
                    else "🔓 Déverrouillé (interaction autorisée)"
                )
                lines.append(f"- **Verrou agent** : {lock_label}")
                lines.append(f"- **État processus** : {'Actif' if meta.get('alive', True) else 'Terminé'}")

        # Résumé (Smart Context)
        if r.get("summary"):
            lines.append(f"\n**Résumé** :\n{r['summary'][:500]}")

        return "\n".join(lines)
