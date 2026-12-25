# État de la Dette Technique ECHO v6 (Audit v6.68.7 — 2026-12-25 — Post-Assainissement 6.6.9)

Ce document recense les 6 chantiers architecturaux suivis depuis l'audit d'assainissement `6.6.9`, mis à jour à partir du code source réel en version `6.68.7` (`UI_VERSION` `6.68.2.1`, ancrages exacts, éléments clôturés, reliquats et architectures cibles).

| # | Chantier | Statut |
|---|---|---|
| 1 | Éradication finale du pont `eval(JS)` V5 (UCTP & Exécution Dynamique) | **Résolu (`v6.63.0`)** |
| 2 | Fusion Cognition dans `/echo/v1/wm/ws` & fin du polling SQLite `0.25s` | **Résolu (`v6.21.10`)** |
| 3 | Souveraineté MPSI Offline WebGPU & vendor-assets (`src/lib/stores/echo/index.ts`, `echo_assets.py`) | **Partiellement résolu (`v6.6.12` / `v6.48.1`)** |
| 4 | Hygiène mémoire longue durée Backend (Verrous, Clients HTTP, Pagination Qdrant) | **Résolu (`v6.21.10` / `v6.63.1` / `v6.65.3`)** |
| 5 | Nettoyage profond du tunnel amont Open WebUI & Modales UX | **Partiellement résolu (`v6.22.0` / `v6.54.1` / `v6.62.7`)** |
| 6 | Vigile Sémantique Pré-Outil Conditionnel (Étage 2 MPSI) | **En réserve** |

---

## 1. Éradication finale du pont `eval(JS)` V5 (UCTP & Exécution Dynamique) — [RÉSOLU — v6.63.0]

### Éléments résolus
- **Clôture intégrale en `v6.63.0` (zéro reliquat actif, `test_uctp_eradication.py`)** :
  - **HUD de clonage (`#echo-clone-hud`)** : `15-owui-events/echo_chat_cloned_event.py` (`v6.62.6.1`) migré vers l'événement typé `echo_clone_hud` (`mount` / `update` / `close` garanti en `finally:`) poussé par `EchoWindowManager.send_to_user` sur `/echo/v1/wm/ws`, stocké dans `echoCloneHud` (`src/lib/stores/echo/index.ts` `v6.62.6.1`, timeout 25s, purge `closeWmSocket()`) et rendu par `src/lib/components/echo/EchoCloneHud.svelte` (`v6.62.6.1`) monté dans `src/routes/(app)/+layout.svelte`.
  - **Export PDF (`print_pdf_action.py`)** : `13-owui-actions/print_pdf_action.py` (`v6.62.6.1`) migré vers l'appel RPC typé `events.call("echo:print_message", {"selector": f"#message-{safe_msg_id}"})`, traité nativement par `src/lib/utils/echoPrint.ts` (`v6.62.6.1`, validation `^#[A-Za-z0-9_-]+$`, isolation `@media print`, cleanup idempotent, timeout 60s).
  - **Suppression de `new Function(...)`** : bloc `type === 'execute'` remplacé par le dispatch typé `type === 'echo:print_message'` dans `16-docker-echo-webui/src/lib/components/chat/Chat.svelte` (`0` occurrence de `new Function(` / `type === 'execute'`).
  - **Purge complète UCTP & `window.EchoWM` backend** : `14-owui-libs/echo_events.py` (`v6.62.6.1`, retrait `_wrap_wm_js`, `_build_uctp_frames`, `emit_execute`, `_call_via_socket_caller`, `_reassemble_uctp_payload`, `call_execute`), `14-owui-libs/echo_window_manager.py` (`v6.62.6.1`, retrait `_pending_calls`, `_recent_execs`, `register_exec`, `_broadcast_execute`, `emit_js`, `call_js`, branche `rpc_result`, clé `pending_calls`), `14-owui-libs/echo_ui.py` (`v6.62.6.1`, retrait `window.EchoWM.isReplaying` et `get_print_isolation_js`), et `14-owui-libs/echo_constants.py` (`v6.62.6.1`, retrait `ECHO_UCTP_CHUNK_SIZE`).
- **Suppression des modales JS injectées (`v6.20.3.1`)** : `EchoUI.get_custom_modals_js()` et `get_sanitize_html_js()` ont été supprimés de `14-owui-libs/echo_ui.py` (`v6.62.6.1`). Seul subsiste `get_media_export_js()` (vues HTML `image_viewer` et `build_rich_view_html`).
- **Migration des 4 outils vers les événements natifs (`0` appel `call_execute`/`emit_execute`)** :
  - `12-owui-tools/generalist_tools.py` (`v6.54.1.1`) : `ask_user_input` (L239) passe par `events.call("request:user_input", ...)` (L360) vers `AskUserCard.svelte` ;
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
- **Suppression des 3 méthodes orphelines d'`echo_events.py` (`v6.54.0.1`)** : `wait_hud_action`, `resolve_live_session` et `trigger_action` retirées.
- **Suppression de l'appel mort `window.EchoWM.hydrateChatState` (`v6.54.0.1`)** dans `15-owui-events/echo_chat_cloned_event.py`.

---

## 2. Fusion Cognition dans `/echo/v1/wm/ws` & fin du polling SQLite `0.25s` — [RÉSOLU — v6.21.10]

### État actuel (Vérifié intact en v6.63.1)
- **Suppression du flux SSE et du polling** : La route `/echo/v1/cognition/{chat_id}/stream`, `_get_cognition_state_sig` et la boucle `await asyncio.sleep(0.25)` sont absentes de `16-docker-echo-webui/backend/open_webui/echo/routers/cognition.py` (`v6.57.1.1` ; snapshot actif sur `GET /{chat_id}/snapshot`, L905).
- **Bus push unifié** : `bump_cognition_seq` (`14-owui-libs/echo_subagent_hub.py` `v6.61.2.1`, L210) et `EchoStateManager` (`14-owui-libs/echo_state_manager.py` `v6.57.1.1`, bascule intégrale sur `save_tool_call` L764 / `get_tool_call` L804 — shims `save_call_bridge`/`get_call_bridge` supprimés ; `save_thread_step` L1366, `delete_thread` L1486, `delete_thread_step` L1527) déclenchent `EchoWindowManager.notify_cognition_update` (`14-owui-libs/echo_window_manager.py` `v6.62.6.1`, L481), qui pousse `echo_cognition_update` de manière thread-safe sur `/echo/v1/wm/ws`.
- **Réception Frontend coalescente** : `16-docker-echo-webui/src/lib/stores/echo/index.ts` (`v6.62.6.1`) consomme `wm_connected` (L1244), `echo_open_tab` (L1307) et `echo_cognition_update` (L1474) sans `EventSource` ni polling.
- **Note multi-processus** : Le bus en mémoire suppose `UVICORN_WORKERS=1`. Si `UVICORN_WORKERS > 1` est activé ultérieurement, le bus devra être adossé à Redis Pub/Sub.

---

## 3. Souveraineté MPSI Offline WebGPU & vendor-assets (`src/lib/stores/echo/index.ts`, `echo_assets.py`) — [PARTIELLEMENT RÉSOLU — v6.6.12 / v6.48.1]

### État actuel (Vérifié intact en v6.63.1)
- **Internalisé** : L'import JS `@huggingface/transformers` (L2062) et les binaires `.wasm`/`.jsep.*` (`wasmPaths = '/wasm/'`, L2068, copiés via `vite.config.ts`) sont 100 % locaux dans `16-docker-echo-webui/src/lib/stores/echo/index.ts` (sans CDN jsDelivr, `kokoro.worker.ts` supprimé).
- **Internalisé (`vendor-assets`, `v6.48.1.2`)** : `14-owui-libs/echo_assets.py` (`v6.48.1.2`) et `16-docker-echo-webui/backend/open_webui/echo/routers/assets.py` (`v6.48.1.2`, `GET/HEAD /echo/v1/assets/{asset_path:path}`) servent un registre SSOT local (`/opt/ECHO/vendor-assets`, pré-sync `echo-sync.sh`, modes `local_first`/`cdn_fallback`/`local_only`/`cdn_only`) de **20 clés / 22 fichiers CDN** couvrant les vues riches et les portails `admin`/`auth`/`user-manager`.
- **Reliquat distant** : `transformers.env.allowLocalModels = false` subsiste (L2066 ; aucune occurrence de `allowRemoteModels` ni `localModelPath`) pour le téléchargement initial de `ECHO_EDGE_TARGET_REPO = 'onnx-community/harrier-oss-v1-0.6b-ONNX'` (L996) depuis Hugging Face Hub (mis en cache navigateur ensuite ; aucun `.onnx` embarqué dans `static/` et hors plafond `ECHO_ASSETS_MAX_FILE_BYTES = 25 MiB`). Les sources ponctuelles des rendus `map` (OpenFreeMap) et `bio` (RCSB PDB / PubChem) demeurent distantes.

### Architecture cible (reliquat)
- Héberger localement le modèle d'embedding quantifié sous `/static/` et basculer `allowRemoteModels = false` / `localModelPath` vers les routes locales servies par `echo-webui` pour un fonctionnement 100 % air-gapped.

---

## 4. Hygiène mémoire longue durée Backend (Verrous, Clients HTTP, Pagination Qdrant) — [RÉSOLU — v6.21.10]

### État actuel (Vérifié intact en v6.63.1)
- **Verrous faibles bornés automatiquement** : `_CHAT_CLONE_LOCKS`, `_CODEX_LOCKS`, `_SKILL_LOCKS` en `weakref.WeakValueDictionary` protégés par `_PATHS_LOCK` (L63) dans `14-owui-libs/echo_paths.py` (`v6.61.3.2`, L64-66), et `_SUBAGENT_LOCKS` en `weakref.WeakValueDictionary` dans `14-owui-libs/echo_subagent_hub.py` (`v6.61.2.1`, L148). Dans `14-owui-libs/echo_assets.py` (`v6.48.1.2`, L57), `_FILE_LOCKS` est borné aux 22 `relpath` whitelistés.
- **Mutualisation HTTP** : `echo_http._get_global_client()` utilisé sur les 5 routes + `_ensure_meta_collection` (L198, L356, L437, L549, L624) de `16-docker-echo-webui/backend/open_webui/echo/routers/meta_artifacts.py` (`v6.51.3.1`) et dans `get_vault_schemas` (L294, `_get_global_client()` L304) de `16-docker-echo-webui/backend/open_webui/echo/routers/vault.py` (`v6.55.9.1`). Les appels vers `echo-coding-worker` de `14-owui-libs/echo_window_manager.py` (`v6.62.6.1`) utilisent `echo_http.get_internal_http_client()` (L599, L612, L800, L958, L1111).
- **Pagination Qdrant complète** : Boucle de scroll paginée via `next_page_offset` (L238) par lots de `500` points dans `list_meta_artifacts` (`meta_artifacts.py` L188).
- **Audit nouveaux modules (`v6.55.0`–`v6.63.1`) & résolution complète de la micro-dette HTTP auxiliaire (`v6.63.1`)** : verrous/caches bornés dans `echo_telemetry.py` (`v6.61.0.1`), `echo_evals.py` (`v6.62.5.1`), `echo_eval_bridge.py` (`v6.62.6.1`) et `echo_pricing.py` (`v6.62.6.1`) ; inférence `engines/{ollama_client,openai_compat}/driver.py` (`v6.62.5.1`) sur `echo_http._get_global_client()`. Durcissement event-loop (`WeakKeyDictionary` + `RLock`) et `follow_redirects=False` explicite appliqués dans `echo_http.py` (`v6.62.6.1`) ; mutualisation intégrale des 6 modules auxiliaires (`engines/{ollama_client,openai_compat}/{auth,media}.py` et `echo_pricing.py` sur `echo_http._get_global_client()`, `echo_eval_bridge.py` sur `echo_http.get_internal_http_client()`, tous en `v6.62.6.1`, `0` `httpx.AsyncClient` résiduel).
- **Mutualisation HTTP Qdrant restante (`v6.65.3`)** : les 7 derniers appels `httpx.AsyncClient` éphémères vers Qdrant (`14-owui-libs/echo_rag.py`, `14-owui-libs/echo_ingestion.py`, `14-owui-libs/echo_session_clone.py`, `16-docker-echo-webui/backend/open_webui/echo/channels_service.py`, tous en `v6.65.2.1`) sont basculés sur `echo_http.get_internal_http_client()` avec timeouts explicites par requête (`30.0s` / `60.0s` / `timeout` / `3.0s`), `0` `httpx.AsyncClient(` résiduel verrouillé par `test_qdrant_modules_use_internal_http_pool`.

---

## 5. Nettoyage profond du tunnel amont Open WebUI & Modales UX — [PARTIELLEMENT RÉSOLU — v6.22.0 / v6.54.1 / v6.62.7]

### Éléments résolus
- **Aplatissement de `InputMenu.svelte`** : aucune référence active à `Notes`, `Knowledge`, `Chats` ou `Webpage`.
- **Purge de la compaction contextuelle amont (`v6.22.0`)** : suppression de `utils/context_compaction.py`, retrait de ses appels dans `utils/middleware.py` et suppression de `ContextCompactionLabel.svelte`, `SlashCommands.svelte`, `contextUsage.ts`.
- **Suppression des 6 composants hérités Open WebUI (`v6.54.1`)** :
  - 5 orphelins à 0 import : `ChatTabs/VoiceNote.svelte`, `ChatTabs/Browser.svelte`, `InputMenu/{Chats,Knowledge,Notes}.svelte` ;
  - Débranchement et suppression de `ChatTabs/SideChat.svelte` (`ChatTabs.svelte` avec suppression des props inutilisées `folderId`/`systemPrompt`, `Chat.svelte` `-2` erreurs TS préexistantes, `stores/index.ts` retrait `openSideChatIds`/`sideChatRequest`, `routes/+layout.svelte` simplifié).
  - Gain `svelte-check` mesuré : **`-50` erreurs, `0` nouveau warning, `-4` fichiers** (`4971 E / 209 W` → `4921 E / 209 W`).
- **Migration intégrale des 7 `confirm()` / `window.confirm()` vers `ConfirmDialog.svelte` (`v6.54.1`, `0` occurrence restante dans `components/echo/`, zéro nouvelle clé i18n)** :
  - `EchoMetaArtifacts.svelte` (1), `EchoSkills.svelte` (1), `EchoVaultTab.svelte` (1) et `EchoCodexTab.svelte` (4 via un unique état déclaratif `confirmDialog`).
- **Migration intégrale des 3 `prompt()` d'`EchoCodexTab.svelte` vers `ConfirmDialog.svelte` (`v6.62.7`, `0` occurrence `confirm()`/`prompt()` restante dans `components/echo/`, zéro nouvelle clé i18n)** :
  - `handleMkdir`, `handleNewFile` et `handleRestore` (saisie mono-ligne via `<slot>` dans `EchoCodexTab.svelte`, sans modification amont de `ConfirmDialog.svelte`, validation native `Enter` et curseur positionné en fin de préfixe).

### Reliquats vérifiés
- **Tunnel backend amont sous contrainte de rebase** :
  - `16-docker-echo-webui/backend/open_webui/utils/middleware.py` (9 hooks `# [ECHO-V6-HOOK]`) ;
  - `16-docker-echo-webui/backend/open_webui/utils/payload.py` (0 hook ECHO, intact) ;
  - `16-docker-echo-webui/UPSTREAM_LOCK.json` (`base_tag: "v0.13.2"`, `extracted_at: "2026-11-08"`, 35 `backported_commits`).
- **Side-Chat natif implémenté (`v6.68.2.1`)** : l'ancien composant hérité `ChatTabs/SideChat.svelte` a été remplacé par le Side-Chat natif ECHO (`14-owui-libs/echo_side_chat.py` `v6.68.2.1`, `16-docker-echo-webui/backend/open_webui/echo/routers/side_chat.py` `v6.68.2.1`, `EchoSideChatTab.svelte`, table `side_chat_threads` dans `session.db`).
- **Reliquats secondaires hors passe `v6.54.1` (KISS / anti-régression)** :
  - Raccourcis `Shortcut.VOICE_NOTE` et `Shortcut.NEW_CHAT_TAB` dans `src/lib/shortcuts.ts`.

### Architecture cible (reliquat)
- Isoler les branches mortes restantes de `utils/middleware.py` et `utils/payload.py` via des guards minimaux documentés compatibles `UPSTREAM_LOCK.json` (`# [ECHO-V6-HOOK]`).
- Si souhaité lors d'une passe post-rebase : retirer les raccourcis orphelins `VOICE_NOTE`/`NEW_CHAT_TAB`.

---

## 6. Vigile Sémantique Pré-Outil Conditionnel (Étage 2 MPSI — En réserve)

### État actuel (Vérifié inchangé en v6.63.1)
- **Mis en réserve** : Aucune implémentation `pre_tool` conditionnelle dans le code source ; le chantier reste en réserve architecturale.
- **Protections actives** : L'isolation `<REQUETE_UTILISATEUR>`, les invariants `MPAH`/`MPSI`, le Registre Unifié des outils et la coupure d'outils sensibles des sous-agents Web protègent déjà ECHO.
- **Déclencheur futur** : À réévaluer uniquement si un vecteur d'injection indirecte avéré contourne l'isolation actuelle sur un outil critique.

---

## Assainissements hors 6 chantiers (`v6.52.0` → `v6.63.1`)
- **Durcissement Docker & Réseau (`v6.56.1`)** : sidecar L7 Deny-by-Default `31-docker-socket-proxy/docker_proxy.py` (`v6.56.1.1`), retrait du montage direct `docker.sock` sur `echo-admin-manager`, cloisonnement `br-echo-docker` (`00-echo-scripts/echo-firewall.sh` `v6.56.1.1`), authentification `BW_API_TOKEN` et resserrement `API_WHITELIST_IP` sur BunkerWeb (`01-config/bunkerweb-stack.yml` `v6.56.1.1`).
- **Sandbox gVisor fail-closed (`v6.61.0`–`v6.61.1`)** : `runtime: runsc` strict sans fallback `runc`, `sandbox-resolv.conf` + `extra_hosts` (`01-config/stack-echo.yml` `v6.61.0.1`, `00-echo-scripts/install-stack.sh` `v6.61.0.1`), et suppression de `21-docker-coding-worker/sandbox-agent-readme.md` (consolidé dans `tool_advisor`).
- **Gouvernance & Registre des Risques (`v6.59.3`)** : ajout de `RISK.md` et `docs/23_registre_risques.html`.
- **Suppression des shims orphelins `save_call_bridge`/`get_call_bridge` (`v6.54.0.1`)** dans `14-owui-libs/echo_state_manager.py` et migration de `ci/no_regress_tests/test_migration_011_four_dbs.py` vers `save_tool_call(..., continuity_state=...)` / `get_tool_call` + assertion SQL `call_continuity`.
- **Suppression de l'auth legacy (`v6.54.0`)** : `14-owui-libs/echo_auth.py` et table `auth_data` supprimés via migration `013_drop_legacy_auth_data.py` (`v6.54.0.1`, Schéma SQLite v5) au profit de `14-owui-libs/engines/` + `engine_credentials` AEAD.
- **Suppression de `12-owui-tools/gemini_maps_grounding.py`** (remplacé par `echo_maps_tool.py` `v6.52.6.1`).
- **CI anti-régression** : ajout de `.github/workflows/ci.yml`, renforcement de `ci/audit_kiss_ssot.py` (`v6.61.3.1`), et **97 fichiers** (`87` `test_*.py` + `4` `*.test.ts` + `6` auxiliaires/SH : `test_echo_firewall.sh`, `vitest.config.mjs`, `_codex_test_helpers.py`, `_svelte_sonner_stub.mjs`, `_test_isolation.py`, `_test_stubs.py`) dans `ci/no_regress_tests/`.
