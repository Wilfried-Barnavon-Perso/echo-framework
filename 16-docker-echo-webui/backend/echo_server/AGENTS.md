# Serveur ASGI Souverain (`16-docker-echo-webui/backend/echo_server/`)

> Registre de parité documentaire (Passe `#15` de `ci/audit_kiss_ssot.py`) — Licence `SPDX-License-Identifier: Apache-2.0`, architecture étagée stricte `3 → 2 → 1 → 0`.

## Inventaire des Modules (`V7-09` + `V7-10`)

### Étage 0 — Contrats, Constantes & Environnement
- `__init__.py` (`v7.0.0.1`) : package racine `echo_server`.
- `constants.py` (`v7.0.0.2`) : structures immuables SSOT (`AUTH`, `LIMITS`, `LOCKED_403_ROUTES`, `ERROR_MESSAGES`, `SECURITY_HEADERS`, `STATIC_MIME_TYPES`, `USER_PERMISSIONS_DEFAULTS`).
- `env.py` (`v7.0.0.1`) : variables d'environnement (`UI_VERSION`, SSO `X-Echo-Sso-Secret`, `ECHO_MAX_USERS=0`, OTel, cookies, chemins).
- `config.py` (`v7.0.0.1`) : configuration runtime persistée via `HostConfig` et `/api/config`.

### Étage 1 — Runtime, Identité, Stockage & Services `echo/`
- `echo/__init__.py` (`v7.0.0.1`) : sous-package découplé `echo_server.echo`.
- `echo/runtime.py` (`v7.0.0.1`) : chargeur disque plugins (`ensure_echo_sys_path`, `echo_tool_specs`).
- `echo/identity_bridge.py` (`v7.0.0.1`) : pont canonique SSO / `webui.db` / `identity.db` (avatars `M/F/X`).
- `echo/storage.py` (`v7.0.0.1`) : `EchoStorageProvider` autonome et `parse_staged_multipart` (Option A `<= 1120` L).
- `echo/bootstrap.py` (`v7.0.0.1`) : bootstrap déclaratif runtime découplé (`echo_tool_specs`, `echo_turn_engine`, `echo_window_manager`, `echo_scheduler`).
- `echo/channels_service.py` (`v7.0.0.1`) : orchestration canaux ECHO découplée (Option A `<= 2340` L).
- `echo/chat_windowing.py` (`v7.0.0.1`) : fenêtrage `session.db` RO (exempté `sqlite3` Passe `#11`).
- `echo/http_utils.py` (`v7.0.0.1`) : dépendances Auth HTTP/SSE/WS découplées vers `echo_server.auth`.

### Étage 2 — Domaine, Auth & Services
- `rate_limit.py` (`v7.0.0.1`) : `InMemoryRateLimiter` par fenêtres glissantes (zéro Redis).
- `models_registry.py` (`v7.0.0.1`) : registre `app.state.MODELS` depuis `HostModels` / `HostFunctions`.
- `telemetry_otel.py` (`v7.0.0.1`) : instrumentation OpenTelemetry conditionnelle (`ENABLE_OTEL`).
- `auth.py` (`v7.0.0.1`) : Forward Auth SSO HMAC, JWT HS256 (`delegated_chat`), `_REVOKED_JTI_CACHE`, `get_user_for_mfa_verification`, quota `ECHO_MAX_USERS`.
- `auth_service.py` (`v7.0.0.1`) : logique métier `auths`, `sessions` (PKCE S256), `mfa` (PyOTP/Fernet) et `users`.
- `chats_service.py` (`v7.0.0.2`) : `bounded_chat_view` (`1 MiB`), `filter_chat_params`, `delete_{all_user_chats,single_chat,folder_with_tasks}`, `clone_or_fork_chat` (garde canal HTTP 400), `verify_folder_access_update`.
- `workspace_service.py` (`v7.0.0.1`) : `verify_profile_image_url`, `invoke_mcp_app_rpc`, `render_office_preview`, `split_audio_with_ffmpeg`, `run_fast_track_completion`.

### Étage 3 — Transport ASGI & Routeurs REST `/api/v1/*` (`SD3.2a` + `SD3.2b`)
- `middlewares.py` (`v7.0.0.2`) : middlewares Pure ASGI et `SPAStaticFiles` (secret de session éphémère aléatoire `secrets.token_urlsafe(32)` en repli hors prod).
- `app.py` (`v7.0.0.3`) : `create_app()`, `lifespan` (`scheduler_worker_loop`), `HostRuntime.register`, sondes, `18` routeurs `/api/v1/*`, `echo_mount`, statiques (`/static/{asset_path}` avec replis `build/static`, branding, `custom.css` `200`).
- `echo_mount.py` (`v7.0.0.2`) : `18` routeurs `/echo/v1/*` (`19` préfixes), `echo_audio`, modèles/inférence (gardes HTTP `400`/`503` JSON), tâches et relais LAN `WS /ws/edge-embed`.
- `routers/__init__.py` (`v7.0.0.2`) : exports des `18` routeurs REST `/api/v1/*`.
- `routers/auths.py` (`v7.0.0.1`) : `23` routes `/api/v1/auths/*` (`8×403` SSO, `/signout` `200`).
- `routers/sessions.py` (`v7.0.0.1`) : `8` routes PKCE loopback.
- `routers/mfa.py` (`v7.0.0.1`) : `8` routes TOTP/recovery.
- `routers/users.py` (`v7.0.0.3`) : `29` routes utilisateurs (sans `groups`, dict plain sur `/user/{settings,info,variables}`, avatars genrés PNG réels, data-URI base64 et repli PNG `32×32`).
- `routers/chats.py` (`v7.0.0.3`) : `56` routes chats/views/params/resolve/unarchive (setters SQL `pinned`/`archived`/`folder_id`, `windowed`/`limit` sur `GET /{id}`, hydratation `chat`/`share_mode` sur `GET /share/{share_id}`).
- `routers/files.py` (`v7.0.0.1`) : `17` routes fichiers + `office-preview` + streaming.
- `routers/folders.py` (`v7.0.0.1`) : `11` routes dossiers (`403` `share_mode`, `stop_item_tasks`).
- `routers/prompts.py` (`v7.0.0.1`) : `15` routes prompts/history.
- `routers/tools.py` (`v7.0.0.1`) : `23` routes tools/valves/`mcp/app/rpc`.
- `routers/functions.py` (`v7.0.0.1`) : `22` routes (`10` actives + `12×403`).
- `routers/configs.py` (`v7.0.0.1`) : `12` routes configs actives.
- `routers/automations.py` (`v7.0.0.1`) : `9` routes automations/runs.
- `routers/calendars.py` (`v7.0.0.2`) : `14` routes calendriers/RRULE/`/rsvp` (signature `get_events_by_range` corrigée).
- `routers/notifications.py` (`v7.0.0.1`) : `6` routes `/inbox*` curseur ns.
- `routers/search.py` (`v7.0.0.1`) : `1` route `GET /api/v1/search`.
- `routers/tasks.py` (`v7.0.0.1`) : `10` routes `/config` + Fast-Track.
- `routers/audio.py` (`v7.0.0.1`) : `6` routes REST `echo_audio`/`ffmpeg` + `WS /realtime`.
- `routers/utils.py` (`v7.0.0.1`) : `1` route `GET /db/download` (`backup_webui_db`).

### Étage 3 — `20` Modules Routeurs Souverains Transplantés (`echo/routers/`)
- `echo/routers/__init__.py` (`v7.0.0.1`), `echo/routers/_engine_auth_helpers.py` (`v7.0.0.1`).
- `echo/routers/assets.py` (`v7.0.0.1`), `echo/routers/channels_echo.py` (`v7.0.0.1`), `echo/routers/chat_actions.py` (`v7.0.0.1`), `echo/routers/codex.py` (`v7.0.0.1`, Option A `<= 2030` L), `echo/routers/cognition.py` (`v7.0.0.1`, Option A `<= 1680` L), `echo/routers/desktop.py` (`v7.0.0.1`).
- `echo/routers/embeds.py` (`v7.0.0.1`), `echo/routers/i18n.py` (`v7.0.0.1`), `echo/routers/llm_auth.py` (`v7.0.0.1`), `echo/routers/meta_artifacts.py` (`v7.0.0.1`), `echo/routers/models_admin.py` (`v7.0.0.1`, zéro `sqlite3`), `echo/routers/pricing.py` (`v7.0.0.1`).
- `echo/routers/side_chat.py` (`v7.0.0.1`), `echo/routers/skills.py` (`v7.0.0.1`), `echo/routers/telemetry.py` (`v7.0.0.1`, Option A `<= 1350` L, exempté `sqlite3` RO), `echo/routers/terminals.py` (`v7.0.0.1`, Option A `<= 1100` L), `echo/routers/vault.py` (`v7.0.0.1`), `echo/routers/wm.py` (`v7.0.0.1`).
