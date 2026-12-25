# 🌌 ECHO Framework - Connaissance Sémantique : `15-owui-events`

> **ATTENTION AGENTS** : Ce document est la base de connaissances sémantique exclusive du dossier `15-owui-events`. Il complète les règles globales définies dans le `AGENTS.md` à la racine.

## 1. Rôle du Dossier

Ce dossier regroupe les **Fonctions Événementielles (Event Functions, `type: event`)** d'Open WebUI. Contrairement aux Filtres (`inlet`/`outlet`) ou aux Actions interactives, une fonction `Event` est invoquée de manière asynchrone par le bus d'événements interne d'Open WebUI (`publish_event` ➔ `dispatch_event_functions` dans `open_webui/utils/events.py`) lors du déclenchement d'événements du cycle de vie applicatif (`chat.cloned`, `chat.created`, etc.).

Caractéristiques architecturales :
- **Activation Unitaire (`is_active`)** : Les fonctions `type: event` ne possèdent ni le flag `is_global` (`/toggle/global` est sans objet), ni attribut `priority` dans leurs `Valves`. Elles sont sélectionnées globalement dès que `is_active == True` (`Functions.get_functions_by_type("event", active_only=True)`).
- **Isolation Utilisateur par Payload** : Bien qu'enregistrée au niveau système, chaque exécution reçoit l'identité de l'utilisateur déclencheur dans `event["actor"]["id"]` et l'identifiant de la ressource cible dans `event["subject"]["id"]`.

## 2. Cartographie des Fichiers et Algorithmes

### `echo_chat_cloned_event.py`
**Rôle** : Synchronisation Événementielle Atomique du Clonage et du Fork de Session ECHO (v6.62.6.1, sans classe `Valves`, HUD et progression externalisés sous `echo.event.clone.*` via `echo_i18n.resolve_backend_lang`).
- **Sémantique** : Intercepte l'événement `chat.cloned` émis par Open WebUI lors d'une action "Dupliquer la conversation" (Fork au niveau d'un message via `POST /api/v1/chats/{id}/fork`) ou "Cloner" (Sidebar via `POST /api/v1/chats/{id}/clone`), résout si nécessaire les identifiants vivants de la branche cible (`live_ids` via `EchoCompactionEngine.load_active_branch_ids(new_chat_id)`), pilote le HUD Svelte natif bloquant (`EchoCloneHud.svelte` via l'événement typé `echo_clone_hud` poussé sur `/echo/v1/wm/ws` par `EchoWindowManager.send_to_user`, actions `mount`/`update`/`close`, zéro `eval(JS)`/UCTP), et délègue la duplication atomique du conteneur souverain d'ECHO (`/app/backend/data/users/{user_id}/chats/{chat_id}/`) ainsi que des vecteurs Qdrant (`COLLECTION_SESSION_RAG`) au moteur partagé `echo_session_clone` (`sync_cloned_session` + `duplicate_session_rag` recevant `live_ids`), sans aucune dépendance ni lecture dans la base `webui.db`.
- **Algorithme Clé** :
  1. **Verrouillage Concurrentiel (`get_chat_clone_lock`) & HUD Bloquant Typé (`echo_clone_hud`)** : Acquiert un verrou `asyncio.Lock` indexé sur `new_chat_id` dans `echo_paths._CHAT_CLONE_LOCKS` (attendu par `wait_for_chat_clone(chat_id)` dans `new_context_filter.py`) et émet exclusivement vers `user_id` via `get_window_manager().send_to_user(...)` les événements typés `echo_clone_hud` (`mount` → `update` → `close` garanti en `finally:`), rendus par `EchoCloneHud.svelte` (garde-fou 25s côté client).
  2. **Copie Atomique SQLite (`backup_session_db` & `_is_session_db_populated`)** : Duplique `session.db` du parent vers l'enfant via l'API native `src.backup(dst)` exécutée dans `asyncio.to_thread(sync_cloned_session, ...)`, en écrasant toute base `session.db` vide pré-initialisée par `EchoWindowManager` lors de la navigation SPA vers `/c/{new_chat_id}`, ainsi que les bases de continuité `chats/{cid}/engine-*.db` via `echo_session_clone.py` (`v6.65.4.1`).
  3. **Résolution Causale & Élagage à l'État du Message Cloné (`prune_forked_history` & `purge_dead_set`)** :
     - Élimine d'abord les branches mortes via `compute_dead_set` / `purge_dead_set` (`live_ids`) lorsque la session cible ne retient qu'une sous-branche, avec purge coordonnée de `chats/{cid}/engine-*.db` via `echo_session_gc.py` (`v6.65.4.1`).
     - Lorsque `forked_from_message_id` est fourni (ID d'un message `assistant` ou `user`), résout l'ensemble des sous-tours et messages ancêtres (`ancestor_msg_ids`) via `live_msg_ids` et le timestamp de coupure (`cutoff_ts`), en absorbant le décalage `+1s` de fin de tour (`save_tool_call` / `save_message_shadow`).
     - Distingue un **Fork sur le dernier message** (`is_partial_fork == False`, traité comme un clone complet préservant l'intégralité de l'état) d'un **Fork intermédiaire** (`is_partial_fork == True`).
     - Sur un Fork intermédiaire, élague les enregistrements postérieurs au point de fork dans les tables déclaratives agnostiques de `session.db` Schéma v4 (`message_shadows`, `rag_index_state`, `cognitive_threads`, `tool_calls`, `echo_resources`, sans signature) ainsi que dans `chats/{cid}/engine-*.db`, et réaligne `last_model_id` dans `echo_settings` sur le dernier message assistant conservé (`SELECT model_id FROM message_shadows WHERE role = 'model' ORDER BY updated_at DESC, rowid DESC LIMIT 1`).
  4. **Duplication de l'Espace Utilisateur Limitée au Point de Fork (`duplicate_session_domains` & `align_codex_git_to_cutoff`)** :
     - Copie récursivement `files/`, `codex/`, `n8n_workflows/` et `dependencies/`.
     - Sur un Fork intermédiaire, restaure d'abord tous les dépôts Git versionnés `CODEX_VERSIONED_WORKSPACES` (`codex/main`, `codex/plans`, `codex/generated`) au dernier commit $\le$ `cutoff_ts` (`CodexRepo.restore_repo_to_timestamp(cutoff_ts)` avec synchronisation de `echo_resources`), et élague dans `files/`, `n8n_workflows/` et `codex/sandbox/` tout fichier créé après `cutoff_ts` (`_prune_domain_files_to_cutoff`).
     - Réécrit ensuite les symlinks (`rewrite_symlinks`), renomme les fichiers physiques `U_{uid}_C_{orig_cid}_T_*` dans `files/` et `n8n_workflows/` (`rename_cloned_files`), et met à jour `chat_id: {new_cid}` dans le frontmatter YAML des plans de `codex/plans` (`rewrite_codex_plan_frontmatter`).
  5. **Réajustement Intégral du `chat_id` (`reassign_session_ids`) & Duplication RAG Qdrant (`duplicate_session_rag`)** :
     - Met à jour `chat_id = new_cid` et remplace `_C_{orig_cid}_T_` $\rightarrow$ `_C_{new_cid}_T_` ainsi que `/chats/{orig_cid}/` $\rightarrow$ `/chats/{new_cid}/` dans les tables de `session.db` Schéma v4 (`message_shadows`, `cognitive_threads`, `echo_resources`, `tool_calls` et `echo_settings`), puis invalide le cache RAM `EchoWindowManager._chat_states`.
     - Duplique les vecteurs Qdrant de `COLLECTION_SESSION_RAG` (filtrés par `timestamp <= cutoff_ts` si `is_partial_fork`) avec UUID5 déterministe et réajustement de `chat_id` et `source_id`.

## 3. Dépendances Logiques
- S'appuie sur `echo_session_clone.py` (`sync_cloned_session`, `duplicate_session_rag`), `echo_window_manager.py` (`get_window_manager`), `echo_paths.py` (`get_echo_session_path`, `get_chat_clone_lock`) et `echo_codex_git.py` (`CodexRepo.restore_repo_to_timestamp`) dans `14-owui-libs`.
- Déployé et activé automatiquement par `echo/bootstrap.py` (`16-docker-echo-webui`) lors du `lifespan` FastAPI via la synchronisation des fonctions `type: event`.
