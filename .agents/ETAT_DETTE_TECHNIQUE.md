# État de la Dette Technique ECHO v6 (Audit v6.69.8 — 2026-12-27 — Post-Assainissement 6.6.9)

Ce document recense les 6 chantiers architecturaux suivis depuis l'audit d'assainissement `6.6.9`, mis à jour à partir du code source réel en version `6.69.8` (`UI_VERSION` `6.69.5.1`, ancrages exacts, éléments clôturés, reliquats et architectures cibles).

| # | Chantier | Statut |
|---|---|---|
| 1 | Éradication finale du pont `eval(JS)` V5 (UCTP & Exécution Dynamique) | **Résolu (`v6.63.0`)** |
| 2 | Fusion Cognition dans `/echo/v1/wm/ws` & fin du polling SQLite `0.25s` | **Résolu (`v6.21.10`)** |
| 3 | Souveraineté MPSI Offline WebGPU & vendor-assets (`src/lib/stores/echo/index.ts`, `echo_assets.py`) | **Partiellement résolu (`v6.6.12` / `v6.48.1`)** |
| 4 | Hygiène mémoire longue durée Backend (Verrous, Clients HTTP, Pagination Qdrant) | **Résolu (`v6.21.10` / `v6.63.1` / `v6.65.3`)** |
| 5 | Nettoyage profond du tunnel amont Open WebUI & Modales UX | **Résolu (`v7.0.0` — Bascule atomique `V7-16`, `0` Open WebUI, 100 % Apache 2.0)** |
| 6 | Vigile Sémantique Pré-Outil Conditionnel (Étage 2 MPSI) | **En réserve** |

> **Clôture ECHO `v7.0.0` (`Lot V7-16`, `dev_v7`) :** Open WebUI intégralement supprimé (`backend/open_webui/`, ancienne Zone B `src/`, `UPSTREAM_LOCK.json`, `LICENSE_HISTORY`, `pyproject.toml`, `25` paquets pip ORM/Socket.IO/Redis/LangChain). Stack souveraine 100 % `SPDX-License-Identifier: Apache-2.0` sur Python `3.14` (`echo_server/` + `echo_host_store.py v7.0.0.9`) et Svelte 5 Runes (`src/`, `UI_VERSION = 7.0.0.1`, build Vite `4096` Mo). Audit `ci/audit_kiss_ssot.py` (`v7.0.0.8`) : Passes `#1..#16` (`audit_zero_open_webui_references` active, `0` violation). Retrait des 4 suites de test 100 % legacy OWUI (`test_owui_perf_backports.py`, `test_owui_security_and_critical_backports.py`, `test_echo_channel_automations.py`, `test_webui_incremental_models.py`). Correctifs réels capturés en clôture : garde HTTP 400 clone canal (`chats_service.py v7.0.0.2` / `constants.py v7.0.0.2`) et exclusion SQL `is_channel != 1` (`echo_host_store.py v7.0.0.9`).

---

## 1. Éradication finale du pont `eval(JS)` V5 (UCTP & Exécution Dynamique) — [RÉSOLU — v6.63.0]

### Éléments résolus
- **Clôture intégrale en `v6.63.0` (zéro reliquat actif ; gardes anti-régression consolidées en `v6.68.30` dans `ci/no_regress_tests/test_hard_fork_lot4_routers_and_ws_bus.py` L491–L556, ex-`test_uctp_eradication.py`)** :
  - **HUD de clonage (`#echo-clone-hud`)** : `15-owui-events/echo_chat_cloned_event.py` (`v6.62.6.1`) migré vers l'événement typé `echo_clone_hud` (`mount` / `update` / `close` garanti en `finally:`) poussé par `EchoWindowManager.send_to_user` sur `/echo/v1/wm/ws`, stocké dans `echoCloneHud` (`src/lib/stores/echo/index.ts`, timeout 25s, purge `closeWmSocket()`) et rendu par `src/lib/components/echo/EchoCloneHud.svelte` (`v6.62.6.1`) monté dans `src/routes/(app)/+layout.svelte`.
  - **Export PDF (`print_pdf_action.py`)** : `13-owui-actions/print_pdf_action.py` (`v6.68.21.2`) migré vers l'appel RPC typé `events.call("echo:print_message", {"selector": f"#message-{safe_msg_id}"})`, traité nativement par `src/lib/utils/echoPrint.ts` (`v6.62.6.1`, validation `^#[A-Za-z0-9_-]+$`, isolation `@media print`, cleanup idempotent, timeout 60s).
  - **Suppression de `new Function(...)`** : bloc `type === 'execute'` remplacé par le dispatch typé `type === 'echo:print_message'` dans `16-docker-echo-webui/src/lib/components/chat/Chat.svelte` (`0` occurrence de `new Function(` / `type === 'execute'` dans le code ECHO ; seule occurrence résiduelle : bundle tiers vendored `swagger-ui-bundle.js`).
  - **Purge complète UCTP & `window.EchoWM` backend** : `14-owui-libs/echo_events.py` (`v6.68.21.1`, retrait `_wrap_wm_js`, `_build_uctp_frames`, `emit_execute`, `_call_via_socket_caller`, `_reassemble_uctp_payload`, `call_execute`), `14-owui-libs/echo_window_manager.py` (`v6.68.27.1`, retrait `_pending_calls`, `_recent_execs`, `register_exec`, `_broadcast_execute`, `emit_js`, `call_js`, branche `rpc_result`, clé `pending_calls`), `14-owui-libs/echo_ui.py` (`v6.68.27.1`, retrait `window.EchoWM.isReplaying` et `get_print_isolation_js`), et `14-owui-libs/echo_constants.py` (`v6.67.6.1`, retrait `ECHO_UCTP_CHUNK_SIZE`).
- **Suppression des modales JS injectées (`v6.20.3.1`)** : `EchoUI.get_custom_modals_js()` et `get_sanitize_html_js()` ont été supprimés de `14-owui-libs/echo_ui.py`. Seul subsiste `get_media_export_js()` (vues HTML `image_viewer` et `build_rich_view_html`).
- **Migration des 4 outils vers les événements natifs (`0` appel `call_execute`/`emit_execute`)** :
  - `12-owui-tools/generalist_tools.py` (`v6.68.28.1`) : `ask_user_input` (L241) passe par `events.call("request:user_input", ...)` (L362) vers `AskUserCard.svelte` ;
  - `12-owui-tools/agent_orchestration_tool.py` (`v6.57.1.1`) : `manage_skills` (L108) → `_skill_forge` (L193, sans modale) et `_skill_delete` (L383) migré vers `events.confirm(...)` (L436) ;
  - `12-owui-tools/identity_vault_tool.py` (`v6.49.4.1`) : `manage_identity` (L180) migré vers `events.confirm(...)` (L276, L334) ;
  - `12-owui-tools/strategic_planner.py` (`v6.51.3.1`) : `manage_plan` (L214) → `_plan_process` (L713) migré vers `events.confirm(...)` (L769).
- **Sandbox interactive `echo_monitor` (`v6.6.17`)** : `12-owui-tools/code_executor_tool.py` (`v6.61.1.1`) et `14-owui-libs/echo_ui.py` (suppression de `get_floating_monitor_js()`) raccordés nativement à `EchoCanvasTab.svelte` via `/echo/v1/wm/ws`.
- **Actions migrées en natif et supprimées** : `resume_in_new_chat_action.py`, `reset_auth_action.py`, `purge_memory_action.py`.
- **Bus WM frontend purgé de UCTP** : `16-docker-echo-webui/src/lib/stores/echo/index.ts` ne traite plus `wm_execute`, `wm_uctp_chunk` ni `wm_uctp_exec` ; `window.EchoWM` n'existe plus dans tout le dépôt.
- **Suppression des 3 transports doublons `emit_execute` `echo:open-tab` (`v6.54.0.1` / `v6.54.1`)** :
  - `12-owui-tools/echo_codex_tool.py` (`v6.54.0.2`) : retrait de `emit_execute` et de `import orjson as json` local dans `open_codex_ui` (`wm.open_tab` conservé) ;
  - `12-owui-tools/navigation_engine_tool.py` (`v6.57.1.1`) : retrait de `emit_execute` dans `open_browser_ui` (`wm.open_tab` conservé) ;
  - `14-owui-libs/echo_desktop_lib.py` (`v6.54.0.1`) : retrait de `emit_execute` et `import orjson` dans `open_desktop_ui_tab` (`wm.send_to_user("echo_open_tab")` exclusif conservé).
- **Suppression des 3 méthodes orphelines d'`echo_events.py`** : `wait_hud_action`, `resolve_live_session` et `trigger_action` retirées.
- **Suppression de l'appel mort `window.EchoWM.hydrateChatState` (`v6.54.0.1`)** dans `15-owui-events/echo_chat_cloned_event.py`.

---

## 2. Fusion Cognition dans `/echo/v1/wm/ws` & fin du polling SQLite `0.25s` — [RÉSOLU — v6.21.10]

### État actuel (Vérifié intact en v6.68.30)
- **Suppression du flux SSE et du polling** : La route `/echo/v1/cognition/{chat_id}/stream`, `_get_cognition_state_sig` et la boucle `await asyncio.sleep(0.25)` sont absentes de `16-docker-echo-webui/backend/open_webui/echo/routers/cognition.py` (`v6.68.21.1` ; snapshot actif sur `GET /{chat_id}/snapshot`, L904).
- **Bus push unifié** : `bump_cognition_seq` (`14-owui-libs/echo_subagent_hub.py` `v6.61.2.1`, L210) et `EchoStateManager` (`14-owui-libs/echo_state_manager.py` `v6.68.2.1`, bascule intégrale sur `save_tool_call` L976 / `get_tool_call` L1017 — shims `save_call_bridge`/`get_call_bridge` supprimés ; `save_thread_step` L1579, `delete_thread` L1702, `delete_thread_step` L1743) déclenchent `EchoWindowManager.notify_cognition_update` (`14-owui-libs/echo_window_manager.py` `v6.68.27.1`, L710), qui pousse `echo_cognition_update` de manière thread-safe sur `/echo/v1/wm/ws`.
- **Réception Frontend coalescente** : `16-docker-echo-webui/src/lib/stores/echo/index.ts` (`v6.68.27.1`) consomme `wm_connected` (L1307), `echo_open_tab` (L1387) et `echo_cognition_update` (L1554) sans `EventSource` ni polling.
- **Note multi-processus** : Le bus en mémoire suppose `UVICORN_WORKERS=1`. Si `UVICORN_WORKERS > 1` est activé ultérieurement, le bus devra être adossé à Redis Pub/Sub.

---

## 3. Souveraineté MPSI Offline WebGPU & vendor-assets (`src/lib/stores/echo/index.ts`, `echo_assets.py`) — [PARTIELLEMENT RÉSOLU — v6.6.12 / v6.48.1]

### État actuel (Vérifié intact en v6.68.30)
- **Internalisé** : L'import JS `@huggingface/transformers` (L2222) et les binaires `.wasm`/`.jsep.*` (`wasmPaths = '/wasm/'`, L2228, copiés via `vite.config.ts`) sont 100 % locaux dans `16-docker-echo-webui/src/lib/stores/echo/index.ts` (`v6.68.27.1` ; sans CDN jsDelivr, `kokoro.worker.ts` supprimé).
- **Internalisé (`vendor-assets`, `v6.48.1.2`)** : `14-owui-libs/echo_assets.py` (`v6.48.1.2`) et `16-docker-echo-webui/backend/open_webui/echo/routers/assets.py` (`v6.48.1.2`, `GET/HEAD /echo/v1/assets/{asset_path:path}`) servent un registre SSOT local (`/opt/ECHO/vendor-assets`, pré-sync `echo-sync.sh`, modes `local_first`/`cdn_fallback`/`local_only`/`cdn_only`) de **20 clés / 22 fichiers CDN** couvrant les vues riches et les portails `admin`/`auth`/`user-manager`.
- **Reliquat distant** : `transformers.env.allowLocalModels = false` subsiste (L2226 ; aucune occurrence de `allowRemoteModels` ni `localModelPath`) pour le téléchargement initial de `ECHO_EDGE_TARGET_REPO = 'onnx-community/harrier-oss-v1-0.6b-ONNX'` (L1059) depuis Hugging Face Hub (mis en cache navigateur ensuite ; aucun `.onnx` embarqué dans `static/` et hors plafond `ECHO_ASSETS_MAX_FILE_BYTES = 25 MiB`). Les sources ponctuelles des rendus `map` (OpenFreeMap) et `bio` (RCSB PDB / PubChem) demeurent distantes.

### Architecture cible (reliquat)
- Héberger localement le modèle d'embedding quantifié sous `/static/` et basculer `allowRemoteModels = false` / `localModelPath` vers les routes locales servies par `echo-webui` pour un fonctionnement 100 % air-gapped.

---

## 4. Hygiène mémoire longue durée Backend (Verrous, Clients HTTP, Pagination Qdrant) — [RÉSOLU — v6.21.10]

### État actuel (Vérifié intact en v6.68.30)
- **Verrous faibles bornés automatiquement** : `_CHAT_CLONE_LOCKS`, `_CODEX_LOCKS`, `_SKILL_LOCKS` en `weakref.WeakValueDictionary` protégés par `_PATHS_LOCK` (L63) dans `14-owui-libs/echo_paths.py` (`v6.61.3.2`, L64-66), et `_SUBAGENT_LOCKS` en `weakref.WeakValueDictionary` dans `14-owui-libs/echo_subagent_hub.py` (`v6.61.2.1`, L148). Dans `14-owui-libs/echo_assets.py` (`v6.48.1.2`, L57), `_FILE_LOCKS` est borné aux 22 `relpath` whitelistés.
- **Mutualisation HTTP** : `echo_http._get_global_client()` utilisé sur les 5 routes + `_ensure_meta_collection` (L198, L356, L437, L549, L624) de `16-docker-echo-webui/backend/open_webui/echo/routers/meta_artifacts.py` (`v6.51.3.1`) et dans `get_vault_schemas` (L294, `_get_global_client()` L304) de `16-docker-echo-webui/backend/open_webui/echo/routers/vault.py` (`v6.55.9.1`). Les appels vers `echo-coding-worker` de `14-owui-libs/echo_window_manager.py` (`v6.68.27.1`) utilisent `echo_http.get_internal_http_client()` (L828, L841, L1029, L1187, L1351).
- **Pagination Qdrant complète** : Boucle de scroll paginée via `next_page_offset` (L238) par lots de `500` points dans `list_meta_artifacts` (`meta_artifacts.py` L188).
- **Audit modules auxiliaires (`v6.55.0`–`v6.63.1`)** : verrous/caches bornés dans `echo_telemetry.py` (`v6.61.0.1`), `echo_evals.py` (`v6.64.1.1`), `echo_eval_bridge.py` (`v6.68.20.1`) et `echo_pricing.py` (`v6.64.0.1`) ; mutualisation intégrale des 6 modules auxiliaires (`engines/{ollama_client,openai_compat}/{auth,media}.py`, `echo_pricing.py`, `echo_eval_bridge.py`) sur `echo_http` ; durcissement event-loop (`WeakKeyDictionary` + `RLock`) et `follow_redirects=False` dans `echo_http.py` (`v6.62.6.1`), verrouillés par `test_observability_core_and_infra.py` (`test_internal_http_client_injects_trace_headers` L352, `test_global_client_event_loop_isolation_and_no_redirects` L853, ex-`test_internal_http_client.py`).
- **Mutualisation HTTP Qdrant (`v6.65.3`)** : les 7 derniers appels `httpx.AsyncClient` éphémères vers Qdrant (`echo_rag.py`, `echo_ingestion.py`, `echo_session_clone.py`, `channels_service.py`) sont basculés sur `echo_http.get_internal_http_client()` avec timeouts explicites, verrouillé par `test_qdrant_modules_use_internal_http_pool` (`test_session_rag.py` L576).
- **Audit nouveaux modules (`v6.64`–`v6.68`)** : `0` nouveau `httpx.AsyncClient` dans `14-owui-libs/` hors `echo_http.py` (L82 pool global, L120 pool interne, L306 `load_image_as_base64` avec `follow_redirects=True` préexistant). Hors `14-owui-libs/`, 1 client justifié dans `backend/open_webui/echo/routers/wm.py:L479` (proxy streaming SSE d'app sandboxée, `read=None`, `aclose()`). `echo_side_chat.py` (`v6.68.12.1`, `_SIDE_CHAT_LOCKS` L51 en `WeakValueDictionary` sous `_LOCK_GUARD` L50), `echo_host_store.py` (`v6.68.28.1`) et `engines/instances.py` (`v6.64.1.1`) : aucun verrou/cache non borné.
- **Clôture des 2 points de vigilance moteurs Gemini (`v6.68.30`)** :
  - `_DISCOVERY_CACHE` (`14-owui-libs/engines/gemini_vertex/discovery.py` `v6.68.29.1` et `14-owui-libs/engines/gemini_aistudio/discovery.py` `v6.68.29.1`) : purge passive TTL (`300.0s`) et plafond `_DISCOVERY_CACHE_MAX_ENTRIES = 512` (éviction des plus anciennes) via `_store_discovery_cache()` ;
  - `_REFRESH_LOCKS` (`14-owui-libs/engines/gemini_vertex/auth.py` `v6.68.29.1`) : dictionnaire interne basculé en `weakref.WeakValueDictionary` (éviction automatique GC).

---

## 5. Nettoyage profond du tunnel amont Open WebUI & Modales UX — [QUASI RÉSOLU — Hard Fork Lots 1–5 clôturés (v6.68.18–v6.68.28)]

### Éléments résolus
- **Aplatissement de `InputMenu.svelte`** : aucune référence active à `Notes`, `Knowledge`, `Chats` ou `Webpage`.
- **Purge de la compaction contextuelle amont (`v6.22.0`)** : suppression de `utils/context_compaction.py`, retrait de ses appels dans `utils/middleware.py` et suppression de `ContextCompactionLabel.svelte`, `SlashCommands.svelte`, `contextUsage.ts`.
- **Suppression des 6 composants hérités Open WebUI (`v6.54.1`)** : `ChatTabs/{SideChat,VoiceNote,Browser}.svelte` et `InputMenu/{Chats,Knowledge,Notes}.svelte`. Gain `svelte-check` : `-50` erreurs, `-4` fichiers.
- **Migration intégrale des 7 `confirm()` / `window.confirm()` (`v6.54.1`) et des 3 `prompt()` d'`EchoCodexTab.svelte` (`v6.62.7`)** vers un dialogue réactif ; depuis `v6.68.24.1`, tous les composants ECHO (`EchoCodexTab`, `EchoDesktopWorkspace`, `EchoMetaArtifacts`, `EchoSkills`, `EchoVaultTab`, `EchoChannelMenu`) consomment exclusivement `EchoConfirmDialog.svelte` (`0` import de `ConfirmDialog.svelte` OWUI ; `0` `confirm()`/`prompt()` dans `components/echo/**`, y compris `EchoSideChatTab.svelte` et `ui/*.svelte`).
- **Side-Chat natif ECHO (`v6.68.2`–`v6.68.21`)** : `14-owui-libs/echo_side_chat.py` (`v6.68.12.1`), `backend/open_webui/echo/routers/side_chat.py` (`v6.68.21.1`), `EchoSideChatTab.svelte`, table `side_chat_threads` dans `session.db`.
- **Hard Fork ECHO-UI — gel de la contrainte de rebase (`v6.68.18`–`v6.68.28`)** : `16-docker-echo-webui/UPSTREAM_LOCK.json` en `"fork_status": "frozen_hard_fork"` (`frozen_at: "2026-12-26"`, `base_tag: "v0.13.2"`, 35 `backported_commits`, 16 `security_backports` `v0.13.5..v0.14.3`, 5 `critical_ops_backports` clos). Bilan mesuré `a96c0eb6..HEAD` sur `16-docker-echo-webui/` : **`258` fichiers supprimés** (`89` `backend/`, `168` `src/`, `1` autre), `170` modifiés, `20` ajoutés.
  - **Lot 1 (`v6.68.18.2`)** : suppression des routeurs morts (`ollama`, `retrieval`, `notes`, `knowledge`, `memories`, `evaluations`, `skills`, `terminals`) + `70` fichiers `retrieval/`, retrait de `boto3`/`azure-*`/`google-cloud-storage`/`ldap3`/`pycrdt`/`black` (`-36` entrées `requirements.txt`), éradication de Pyodide.
  - **Lot 2 (`v6.68.19.1`)** : remplacement du `xlsx` client (CVE high) par `GET /api/v1/files/{id}/office-preview`, découplage VoiceAvatar/VRM/noVNC/MSAL/Yjs/Leaflet, purge de `92` fichiers UI/routes morts + `58` locales hors des 6 langues ECHO, `-18` paquets npm directs, gain `svelte-check` `-938 E / -25 W / -54 fichiers`.
  - **Lot 3 (`v6.68.20.1`)** : suppression de `10` modules backend niveau 2 (`tools/builtin.py`, `tools/knowledge_fs.py`, `utils/{ask_user,timers,subagents,tool_search,voice_avatar,skill_files,skills,browser}.py`), `-3` deps pip, création de `14-owui-libs/echo_host_store.py` (`v6.68.28.1`, Apache 2.0, `0` import `open_webui`/`sqlalchemy` dans `14-owui-libs/`).
  - **Lot 4 (`v6.68.21.1`)** : frontière données Apache 2.0 sur les `28` `.py` de `backend/open_webui/echo/` (`0` import `open_webui.{models,internal.db,config}`/`sqlalchemy`), bus temps réel souverain `WS /echo/v1/wm/ws` interactif (`echo_interaction_request`/`done`, `echo_toast`, `echo_chat_tasks`, `echo_chat_pending_approval`).
  - **Lot 5 (`v6.68.22.2` + QA `v6.68.24.1`)** : frontière frontend Apache 2.0 sur `76` fichiers Zone A (`0` import `$lib/components/(?!echo/)`), `14` primitives UI clean-room Svelte 4 dans `src/lib/components/echo/ui/` + `src/lib/utils/echo/portal.ts` + `src/lib/stores/echo/hostComponents.ts`.
  - Frontières verrouillées par les passes `# 8` (backend) et `# 9` (frontend) d'`ci/audit_kiss_ssot.py` (`v6.68.22.1`).

### Reliquats vérifiés (Zone B non bloquante)
- **Code amont OWUI résiduel** : `16-docker-echo-webui/backend/open_webui/utils/middleware.py` (`6397` lignes, 9 hooks `# [ECHO-V6-HOOK]` : L171, L1971, L1989, L2130, L2400, L2427, L2881, L5682, L5891) et `utils/payload.py` (`529` lignes, 0 hook ECHO). Contrainte de rebase levée par le gel `frozen_hard_fork`.
- **Résidu UI admin/workspace hors Lot 3 — soldé (correction d'audit `v6.68.30` / doc UI alignée en `6.68.29.2`)** : `workspace/Models/{BuiltinTools,Capabilities,ModelEditor}.svelte` et `admin/Settings/Models/ModelDefaultsPanel.svelte` sont absents du dépôt (supprimés lors du Hard Fork, commit `65bf242d`). `src/lib/utils/ui-visibility.ts` est conservé comme fonctionnalité active (5 importeurs : `apis/configs/index.ts`, `admin/Settings/Interface.svelte`, `admin/Settings/Interface/Visibility.svelte`, `stores/index.ts`, `utils/settings-access.ts`) et ne constitue pas une dette.
- **Migration `showTabs` `'side'` → `'echo-side-chat'`, retrait `chat.side_chat` placebo & purge raccourcis (`v6.68.30`)** : signal `showTabs` migré vers `'echo-side-chat'` (`stores/index.ts`, `MessageInput.svelte`, `ChatTabs.svelte`, `Chat.svelte`) ; onglets legacy `kind === 'side'` purgés dans `chatViewStates.ts` (les seules occurrences `'side'` restantes, L56 dans `stripObsoleteEchoTabs` et L68 dans `serializeChatView`, sont les filtres de purge eux-mêmes ; `'side'` maintenu en tolérance de lecture Pydantic dans `chat_views.py`) ; permission OWUI placebo `chat.side_chat` retirée (`config.py`, `routers/users.py`, `constants/permissions.ts`, `Permissions.svelte`) ; raccourcis orphelins `Shortcut.VOICE_NOTE` et `Shortcut.NEW_CHAT_TAB` retirés (`shortcuts.ts`, `ChatTabs.svelte`).
- **Contrats `'side'` restants** : uniquement tolérance transitoire de désérialisation Pydantic `'side'` dans `backend/open_webui/models/chat_views.py` (L19, `ConfigDict(extra='forbid', strict=True)`).

### Architecture cible (reliquat)
- Lors d'une passe KISS ultérieure : isoler/retirer les branches mortes de `utils/middleware.py` et `utils/payload.py`, puis (après migration DB éventuelle des `chat_views` persistées) retirer la tolérance `'side'` de `chat_views.py` et les filtres de purge associés de `chatViewStates.ts`.

---

## 6. Vigile Sémantique Pré-Outil Conditionnel (Étage 2 MPSI — En réserve)

### État actuel (Vérifié inchangé en v6.68.30)
- **Mis en réserve** : Aucune implémentation `pre_tool` conditionnelle dans le code source ; le chantier reste en réserve architecturale.
- **Protections actives** : L'isolation `<REQUETE_UTILISATEUR>`, les invariants `MPAH`/`MPSI`, le Registre Unifié des outils et la coupure d'outils sensibles des sous-agents Web protègent déjà ECHO.
- **Déclencheur futur** : À réévaluer uniquement si un vecteur d'injection indirecte avéré contourne l'isolation actuelle sur un outil critique.

---

## Assainissements hors 6 chantiers (`v6.52.0` → `v6.68.30`)
- **Durcissement Docker & Réseau (`v6.56.1`)** : sidecar L7 Deny-by-Default `31-docker-socket-proxy/docker_proxy.py` (`v6.56.1.1`), retrait du montage direct `docker.sock` sur `echo-admin-manager`, cloisonnement `br-echo-docker` (`00-echo-scripts/echo-firewall.sh` `v6.56.1.1`), authentification `BW_API_TOKEN` et resserrement `API_WHITELIST_IP` sur BunkerWeb (`01-config/bunkerweb-stack.yml` `v6.56.1.1`).
- **Sandbox gVisor fail-closed (`v6.61.0`–`v6.61.1`)** : `runtime: runsc` strict sans fallback `runc`, `sandbox-resolv.conf` + `extra_hosts` (`01-config/stack-echo.yml` `v6.61.0.1`, `00-echo-scripts/install-stack.sh` `v6.61.0.1`), et suppression de `21-docker-coding-worker/sandbox-agent-readme.md` (consolidé dans `tool_advisor`).
- **Gouvernance & Registre des Risques (`v6.59.3`)** : ajout de `RISK.md` et `docs/25_registre_risques_ai_act.html` (ex-`docs/23_registre_risques.html`).
- **Suppression des shims orphelins `save_call_bridge`/`get_call_bridge` (`v6.54.0.1`)** dans `14-owui-libs/echo_state_manager.py` et migration de `ci/no_regress_tests/test_migration_011_four_dbs.py` vers `save_tool_call(..., continuity_state=...)` / `get_tool_call` + assertion SQL `call_continuity`.
- **Suppression du shim legacy `echo_gemini_client.py` (`v6.69.8`)** : `14-owui-libs/echo_gemini_client.py` supprimé, hooks mocks/orphelins purgés (`echo_orchestrator.py` `6.69.7.2`, `echo_core.py` `6.69.7.1`, `echo_subagent_hub.py` `6.69.7.2`, `engines/helpers.py` `6.69.7.1`, `echo_constants.py` `6.69.7.1`, `echo_protocol.py` `6.69.7.1`), 4 clés i18n orphelines retirées sur 6 langues, et garde AST `LEGACY_CLIENT_FILE_PRESENT` activée dans `ci/audit_kiss_ssot.py` (`6.69.7.1`).
- **Suppression de l'auth legacy (`v6.54.0`)** : `14-owui-libs/echo_auth.py` et table `auth_data` supprimés via migration `013_drop_legacy_auth_data.py` (`v6.54.0.1`, Schéma SQLite v5) au profit de `14-owui-libs/engines/` + `engine_credentials` AEAD.
- **Suppression de `12-owui-tools/gemini_maps_grounding.py`** (remplacé par `echo_maps_tool.py` `v6.52.6.1`).
- **Moteur `gemini_vertex` & multi-instances (`v6.64.1`–`v6.68.27`)** : `engines/gemini_vertex/{constants,auth,discovery,driver}.py` (`v6.66.0.1`–`v6.68.27.1`), `engines/instances.py` et `engines/admin_config.py` (`v6.64.1.1`), `max_instances=10`, auto-dégradation HTTP 400 thinking persistée en `engine_kv`.
- **PRA Backup/Restore chiffré `EBKP1` (`v6.65.1`)** : chiffrement/restauration admin + streaming BunkerWeb verrouillés par `ci/no_regress_tests/test_backup_restore.py` (`v6.65.1.1`).
- **Backports sécurité & ops OWUI (`v0.13.5..v0.14.3`)** : 16 correctifs sécurité (GHSA, WAL backup `aiosqlite`, SSRF/CSP/CORS/template injection) + 5 backports critiques ops, appliqués avant gel `frozen_hard_fork`.
- **CI anti-régression** : `.github/workflows/ci.yml`, renforcement de `ci/audit_kiss_ssot.py` (`v6.68.22.1`, passes `# 8` et `# 9` Apache 2.0), consolidation de la suite à **102 fichiers** (`90` `test_*.py` + `6` `*.test.ts` + `6` auxiliaires/SH : `test_echo_firewall.sh`, `vitest.config.mjs`, `_codex_test_helpers.py`, `_svelte_sonner_stub.mjs`, `_test_isolation.py`, `_test_stubs.py`) dans `ci/no_regress_tests/`. Fusions `v6.68.30` : `test_hard_fork_lot{1,2}_*` → `test_hard_fork_pruning.py`, `test_owui_security_backports.py` + `test_owui_lot2_critical_backports.py` → `test_owui_security_and_critical_backports.py`, `test_uctp_eradication.py` → `test_hard_fork_lot4_routers_and_ws_bus.py`, `test_internal_http_client.py` → `test_observability_core_and_infra.py`.

### Micro-dettes résiduelles tracées
- **Shim de transition** : `14-owui-libs/echo_gemini_client.py` (`v6.64.0.1`, L15 : délégation RAG et streams mémoire vers `echo_rag` et `engines`).
- **Dérive documentaire** : `16-docker-echo-webui/AGENTS.md` (L147) liste encore comme « résidu frontend hors Lot 3 » 4 fichiers supprimés (`BuiltinTools`, `Capabilities`, `ModelEditor`, `ModelDefaultsPanel`) et `ui-visibility.ts` (actif).
