# 16-docker-echo-webui — ECHO-UI V7 & Serveur ASGI Souverain (Apache 2.0)

> **Source de Vérité Locale** : Ce document décrit l'architecture souveraine d'`ECHO-UI V7` (`16-docker-echo-webui/`), intégralement sous **Apache License 2.0** (`0` dépendance, import ou licence Open WebUI).

## 1. Architecture & Runtime

- **Backend ASGI (`backend/echo_server/`)** : FastAPI + Uvicorn sur **`python:3.14-slim-trixie`**, démarré via `python3 -m uvicorn echo_server.app:app --host 0.0.0.0 --port 8080 --forwarded-allow-ips *`. Détail module par module dans [`backend/echo_server/AGENTS.md`](backend/echo_server/AGENTS.md).
- **Frontend SPA (`src/`)** : Svelte 5 Runes + SvelteKit `adapter-static` + Tailwind v4 (`417` fichiers : `347` clean-room V7 + `69` fichiers Zone A transplantés + `remoteKeyboard.test.ts`). Build Vite avec `--max-old-space-size=4096` (`package.json` et `Dockerfile`), shim `CHARTJS_UMD_SPEC` (`chart.js/dist/chart.umd.min.js(?raw)` dans `vite.config.ts`).
- **Assets & i18n** :
  - Catalogue unique `14-owui-libs/locales/{fr,en,es,de,it,pt}.json` servi par `GET /echo/v1/i18n/{lang}` (`0` `translation.json`).
  - Logos et avatars genrés (`user-echo-{neutre,homme,femme}.png`) synchronisés au démarrage par `echo_server/echo/bootstrap.py` depuis `_assets/images/` vers `backend/echo_server/static/`.
  - `vite-plugin-static-copy` publie les binaires WASM (`onnxruntime-web` et `pdfjs-dist`) sous `/wasm/`.
- **Bus Temps Réel Unique** : `WS /echo/v1/wm/ws` (`protocol_version: 2`) + SSE standard (`0` `Socket.IO`, `0` `Redis`). Relais LAN `WS /ws/edge-embed` dans `echo_server/echo_mount.py`.

## 2. Invariants Inter-Services

1. **Service & Versioning** :
   - Service Docker : `echo-webui` (`10.20.40.100:8080`, volume `echo-webui-data:/app/backend/data`).
   - Version frontend disjointe : **`UI_VERSION` `7.0.0.1`** (UTF-8 LF sans newline final), alignée avec `Dockerfile` `LABEL version="7.0.0.1"` et lue par `scripts/build-info.js::resolveUiVersion()` (contrôlé par `test_visual_engines_html.py`).
2. **Quota Utilisateurs & Sécurité** :
   - **`ECHO_MAX_USERS = 0`** par défaut (illimité, aucune clause 4 tierce).
   - Forward Auth SSO BunkerWeb (`X-Webui-{User,Name,Gender}`, `X-Echo-Sso-Secret`) ou mode LAN local sans BunkerWeb.
   - `100 %` des `.svelte`, `.ts`, `.js` de `src/` portent `SPDX-License-Identifier: Apache-2.0` (Passe `#9` CI).
3. **Architecture DIP & Agnosticisme Moteurs** :
   - Les `77` fichiers Zone A (`apis/echo/`, `components/echo/`, `utils/echo/`, `LlmAuth.svelte`, `llm_auth/`, `EchoAdminModels.svelte`, `EchoCompactionBoundary.svelte`, `stores/echo/*`, `tabs.ts`, `AiChip.svelte`, `3` routes workspace, `service-worker.ts`) consomment la SPA via les **`5` slots DIP** enregistrés dans `src/routes/(app)/+layout.svelte` (`Markdown`, `Messages`, `NativeDesktop`, `AutomationModal`, `RichTextInput` via `RichTextInputDipBridge.svelte`).
   - Zéro ID moteur codé en dur dans l'UI (Passe `#5b` CI `audit_ui_engine_agnosticism`).
4. **Dépendances & Outillage** :
   - `backend/requirements.txt` épuré (`0` `sqlalchemy`, `alembic`, `aiosqlite`, `python-socketio`, `redis`, `starsessions`, `langchain-core`, `mcp`, `pydub`, `requests`, `validators`, `pandas`).
   - `package.json` (`"name": "echo-webui"`, `"version": "7.0.0"`, `0` `socket.io-client`, `0` `crypto:verify`).
   - Contrôles : `npm run check` (`0` erreur), `npm test` (`vitest run --config ../ci/no_regress_tests/vitest.config.mjs`), `npm run build` (`4096` Mo).
   - `Dockerfile` Stage 2 (`golang:1.27-alpine`) compile `EchoDesktopAgent-Setup.exe` + `manifest.json` vers `/app/static/desktop`.
