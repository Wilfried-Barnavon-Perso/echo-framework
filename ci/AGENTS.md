# CI Anti-Régression (`ci/`)

> **ATTENTION AGENTS** : Ce document décrit le périmètre et la discipline de validation du dossier `ci/`, alignés sur [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).

## 1. Inventaire Local
- `audit_kiss_ssot.py` (`v7.0.0.7`) : audit AST deterministe KISS/SSOT exécuté en CI (Python 3.14), incluant `14-owui-libs/echo_paths.py`, `14-owui-libs/echo_host_store.py`, `14-owui-libs/echo_net_safety.py`, `14-owui-libs/echo_http.py`, `14-owui-libs/echo_tool_specs.py`, `14-owui-libs/echo_turn_engine.py` et `14-owui-libs/echo_scheduler.py` dans `extra_files`, les passes `# 7..# 10` historiques et les **5 gardes mécaniques AST V7** (`# 11` `audit_v7_layered_architecture`, `# 12` `audit_v7_no_private_cross_module_access`, `# 13` `audit_v7_modularity_loc_budget` avec `_V7_LOC_TRANSPLANTED_ECHO_BUDGETS`, `# 14` `audit_v7_no_single_use_default_constants`, `# 15` `audit_v7_docs_version_parity`).
- `requirements-ci.txt` : dépendances Python des jobs CI.
- `no_regress_tests/` :
  - Helpers partagés : `_test_isolation.py` (`sys.path`, `sys.modules`, `logging`), `_codex_test_helpers.py` et `_test_stubs.py`.
  - Suites Python `test_*.py` (`unittest`, incluant `test_hard_fork_lot3_host_store.py` validant `echo_host_store.py`, la frontière AST `0` import `open_webui`, l'élagage backend Niveau 2 et `get_chat_turn_lock`, `test_hard_fork_lot4_routers_and_ws_bus.py` `v6.68.21.1` validant la passe `# 8`, les DAOs étendus `echo_host_store.py`, le bus RPC interactif `EchoWindowManager` / `EchoEvents` / `echo_tasks` / `print_pdf_action`, la préservation de `active` sur `echo_chat_pending_approval` (`test_pending_approval_clear_preserves_active_when_tasks_running`) et la reconnexion/timeout, ainsi que `test_hard_fork_lot5_echo_ui_apache2.py` `v6.68.22.3` validant la passe `# 9` (`>= 76` fichiers), les `14` primitives `echo/ui`, `portal.ts`, `bind:autoScroll` (`EchoSideChatTab.svelte`), `echo.codex.office_preview_truncated` (`FileItemModal.svelte`), l'absence de `href="/workspace/knowledge"` (`Knowledge.svelte`), l'enregistrement DIP `+layout.svelte`, les invariants légaux v6 et la garde de fermeture transitive `package-lock.json` (`test_package_lock_transitive_closure_npm10_ci`), et `test_v7_tool_specs.py` (`v7.0.0.1`, parité snapshot OpenAPI à diff nul sur `19` fichiers / `82` méthodes `@echo_tool`, binding/valves/loader et garde AST Apache-2.0), et `test_v7_wm_streaming_bus.py` (`v7.0.0.1`, `28` tests `SD2.3` : `protocol_version: 2`, `10` trames S→C, `15` `sub_type`, `request:elicitation`, clamp `10_000..600_000 ms`, `4` RPC `chat_*`, éviction FIFO sélective, chats temporaires isolés et garde AST/FIFO), et `test_v7_turn_engine.py` (`v7.0.0.1`, `17` tests couvrant `SD2.2` / `F-D2-08`..`F-D2-18` & `F-D2-25`, invariants `BLQ-13`, `EchoSystemEventBus`, SSE OpenAI/`EchoEvalBridge`, AST & FIFO anti-fragile), et `test_v7_scheduler.py` (`v7.0.0.1`, `22` tests couvrant `SD2.4` / `F-D2-26`..`F-D2-28`, RRULE/CRON `ZoneInfo`, FIFO, coalescing, TTL 3h, cibles `chat`/`persistent`/`existing`/`channel` `1A+2A`, `_check_calendar_alerts`, anti-deadlock post-tour & garde FIFO anti-fragile), et `test_v7_architecture_guards.py` (`v7.0.0.1`, validation passante/bloquante des passes AST `# 11..# 15`, `echo_paths.is_chat_clone_locked` et compatibilité de signature `HostRuntime.link_existing_file_to_chat` ↔ `EchoStorageProvider.link_existing_file_to_chat`), et `test_v7_echo_server_core.py` (`v7.0.0.1`, `11` scénarios `httpx.ASGITransport` noyau ASGI `V7-09`), et `test_v7_echo_server_routes.py` (`v7.0.0.1`, `7` scénarios Porte #2 `V7-10` : `12×403` `functions`, `chats`/`folders`/`files`/`tools`/`calendars`/`inbox`/`search`/`tasks`/`utils`, `19` montages `/echo/v1/*`, WS v2 + relais LAN, fixture V6/`EBKP1`, AST `0` `open_webui`)).
  - Suite shell `test_echo_firewall.sh` (`bash`).
  - Configuration Vitest unifiée `vitest.config.mjs` (stub `_svelte_sonner_stub.mjs`) couvrant les `6` suites `ci/no_regress_tests/*.test.ts` (`test_echo_channel_mentions`, `test_echo_desktop_tabs`, `test_echo_channel_header_controls_ui`, `test_echo_side_chat_ui`, `test_wm_ws_interactions_ui` incluant la préservation de `active` et `registerFolderChatActiveHandler`, `test_echo_ui_primitives` incluant `echoPortal`, pile LIFO `registerEchoEscapeLayer`, `lockEchoBodyScroll`, `computeFloatingPosition` et contrats statiques des primitives) ainsi que les `4` suites Frontend `16-docker-echo-webui/src/**/*.test.ts` (`remoteKeyboard`, `windowedHistory`, `tabs`, `versionDiff`) — **`10` suites / `67` tests**.
- Suites Go hors `ci/` : `29-desktop-agent/**/*_test.go` (`go vet ./... && go test ./...`, cross-platform sous `ubuntu-latest`).

## 2. Règle Impérative : CI Verte Avant Tout `git push`
Le workflow `.github/workflows/ci.yml` se déclenche sur `push` (`main`, `dev`), `pull_request`, `workflow_dispatch` et `schedule`. Pour éviter les alertes GitHub inutiles, **aucun `git push` vers `dev` ou `main` NE DOIT être exécuté** tant que les contrôles applicables aux fichiers modifiés ne sont pas verts localement :

### Contrôles obligatoires (jobs déclenchés sur `push`)
1. **Audit KISS/SSOT** :
   ```powershell
   python ci/audit_kiss_ssot.py
   ```
2. **Suite Python anti-régression** (cible CI : Python `3.12` et `3.14`) :
   ```powershell
   python -u -X faulthandler -m unittest discover -s ci/no_regress_tests -p "test_*.py" -v
   ```
3. **Suite shell pare-feu** (si scripts réseau/pare-feu ou tests associés modifiés — via Git Bash / WSL sous Windows) :
   ```bash
   bash ci/no_regress_tests/test_echo_firewall.sh
   ```
4. **Suites Frontend Vitest** (si `16-docker-echo-webui/` ou tests TS/Vitest modifiés) :
   ```powershell
   Push-Location 16-docker-echo-webui
   npx svelte-kit sync
   npx vitest run --config ../ci/no_regress_tests/vitest.config.mjs
   Pop-Location
   ```
5. **Suites Go Desktop Agent** (si `29-desktop-agent/` modifié) :
   ```powershell
   Push-Location 29-desktop-agent
   go vet ./...
   go test ./...
   Pop-Location
   ```
6. **Syntaxe & `flake8` global ECHO** (Python `3.14` en CI) : `py_compile` + `flake8 --select=E9,F63,F7,F82,F401,F841` sur `10-*..31-*` (hors `16-docker-echo-webui` amont), `16-docker-echo-webui/backend/open_webui/echo/` et `ci/`.
7. **Manifests Docker Compose** (exécuté en CI sous `ubuntu-latest`) : `docker compose -f 01-config/stack-echo.yml config -q` et `docker compose -f 01-config/bunkerweb-stack.yml config -q`.

> **Note** : sous Windows, aucun `.venv/` n'existe à la racine ; utiliser `.tmp_audit\.venv_functional\Scripts\python.exe` (Python `3.14.2`, `flake8 7.5.0`, dépendances complètes) à la place de `python` ou `.venv\Scripts\python.exe`. Pour les appels `unittest` ciblés hors `discover -s ci/no_regress_tests`, préfixer avec `$env:PYTHONPATH="ci/no_regress_tests";`. Le job `e2e-network` (`test_functional_e2e_office_and_vendor_assets.py` avec `ECHO_RUN_NETWORK_E2E=1`) ne s'exécute que sur `workflow_dispatch` et `schedule`, pas sur `push`.

## 3. Discipline en Cas d'Échec & Concurrence
- **Zéro contournement** : proscrire le contournement d'un test en échec pour pousser ; corriger la cause racine ou la régression avant `git push`.
- **Concurrence multi-chantiers** : si un échec provient exclusivement de modifications non commitées d'un autre chantier actif sur un working tree partagé, ne pas modifier ce chantier ; signaler l'interférence et différer le push.
- **Synchronisation CI** : toute modification de `ci/audit_kiss_ssot.py`, de `ci/requirements-ci.txt` ou des configurations Vitest DOIT rester alignée avec `.github/workflows/ci.yml`.
- **Portabilité Linux CI (`ubuntu-latest`)** : déclarer toute dépendance Python de test dans `ci/requirements-ci.txt` (`httpx[http2]`, `python-dateutil`, `pandas`) ; invoquer les scripts `00-echo-scripts/*.sh` (mode Git `100644`) via `bash <script>` et non en exécution directe ; ne jamais écrire sous `/app/` (rediriger vers `tempfile` / `ECHO_SYSTEM_ENGINES_ROOT`) ni patcher globalement `os.name` ; dans les tests PTY mockés par `_FakePopen`, détacher `master_fd` (et utiliser `_REAL_OS_CLOSE` si `os.close` est mocké).
