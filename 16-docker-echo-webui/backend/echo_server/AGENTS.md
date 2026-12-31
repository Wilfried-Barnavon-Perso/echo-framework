# Serveur ASGI Souverain (`16-docker-echo-webui/backend/echo_server/`)

> Registre de parité documentaire (Passe `#15` de `ci/audit_kiss_ssot.py`) — Licence `SPDX-License-Identifier: Apache-2.0`, architecture étagée stricte `3 → 2 → 1 → 0`.

## Inventaire des Modules (`Lot V7-09`)

### Étage 0 — Contrats, Constantes & Environnement
- `__init__.py` (`v7.0.0.1`) : package racine `echo_server`.
- `constants.py` (`v7.0.0.1`) : structures immuables SSOT (`AUTH`, `LIMITS`, `LOCKED_403_ROUTES`, `ERROR_MESSAGES`, `SECURITY_HEADERS`, `STATIC_MIME_TYPES`, `USER_PERMISSIONS_DEFAULTS`).
- `env.py` (`v7.0.0.1`) : variables d'environnement (`UI_VERSION`, SSO `X-Echo-Sso-Secret`, `ECHO_MAX_USERS=0`, OTel, cookies, chemins).
- `config.py` (`v7.0.0.1`) : configuration runtime persistée via `HostConfig` et `/api/config`.

### Étage 1 — Runtime, Identité & Stockage Souverains (`echo/`)
- `echo/__init__.py` (`v7.0.0.1`) : sous-package découplé `echo_server.echo`.
- `echo/runtime.py` (`v7.0.0.1`) : chargeur disque plugins (`ensure_echo_sys_path`, `echo_tool_specs`).
- `echo/identity_bridge.py` (`v7.0.0.1`) : pont canonique SSO / `webui.db` / `identity.db` (avatars `M/F/X`).
- `echo/storage.py` (`v7.0.0.1`) : `EchoStorageProvider` autonome et `parse_staged_multipart` (`4096 MiB`, plafond Option A `1120` L).

### Étage 2 — Domaine, Auth & Services
- `rate_limit.py` (`v7.0.0.1`) : `InMemoryRateLimiter` par fenêtres glissantes (zéro Redis).
- `models_registry.py` (`v7.0.0.1`) : registre `app.state.MODELS` depuis `HostModels` / `HostFunctions`.
- `telemetry_otel.py` (`v7.0.0.1`) : instrumentation OpenTelemetry conditionnelle (`ENABLE_OTEL`).
- `auth.py` (`v7.0.0.1`) : Forward Auth SSO HMAC `X-Echo-Sso-Secret`, JWT HS256 (`delegated_chat`), `_REVOKED_JTI_CACHE`, API keys, quota `ECHO_MAX_USERS`.
- `auth_service.py` (`v7.0.0.1`) : logique métier `auths`, `sessions` (PKCE S256), `mfa` (PyOTP/Fernet) et `users` (`delete_user_with_task_stop`).

### Étage 3 — Transport ASGI & Routeurs REST (`SD3.2a`)
- `middlewares.py` (`v7.0.0.1`) : middlewares Pure ASGI (`AppHTTPMiddleware`, `AuditLoggingMiddleware`, `SessionMiddleware`, `SPAStaticFiles`).
- `app.py` (`v7.0.0.1`) : `create_app()`, `lifespan`, `HostRuntime.register`, sondes `GET|HEAD /health`, `/ready`, `/health/db`, `/api/version`, `/api/config`, `/api/usage`, statiques.
- `routers/__init__.py` (`v7.0.0.1`) : exports des routeurs `SD3.2a`.
- `routers/auths.py` (`v7.0.0.1`) : `23` routes `/api/v1/auths/*` dont les `8` verrous `HTTP 403` SSO et `POST /signout` `200` sans cookie.
- `routers/sessions.py` (`v7.0.0.1`) : `8` routes `/api/v1/auths/sessions/*` (PKCE loopback `127.0.0.1`).
- `routers/mfa.py` (`v7.0.0.1`) : `8` routes `/api/v1/auths/mfa/*` (TOTP & recovery).
- `routers/users.py` (`v7.0.0.1`) : `29` routes `/api/v1/users/*` (sans `groups`, arrêt tâches sur `DELETE`).
