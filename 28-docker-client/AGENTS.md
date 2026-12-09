# 🌌 ECHO Framework - Connaissance Sémantique : `28-docker-client`

> **ATTENTION AGENTS** : Ce document est la base de connaissances sémantique exclusive du dossier `28-docker-client`. Il complète les règles globales définies dans le `AGENTS.md` à la racine.

## 1. Rôle du Dossier

Ce dossier contient le code source du **Client Worker (`echo-client`)**, conteneur isolé dédié aux connexions clientes sortantes (sessions terminales PTY **SSH** interactives et futurs protocoles sortants).
Contraintes architecturales :
- **Zero `bwrap`**, **Zero Node.js**, **Zero Data Science**.
- **Zero montage `echo-webui-data`** : aucune lecture ni écriture sur le stockage utilisateur/Codex d'Open WebUI.
- **Rootfs en lecture seule (`read_only: true`)** : seuls les répertoires temporaires sous `/tmp/echo_ssh_term_*` sont écrits pendant la durée de vie de chaque session SSH puis supprimés à la fermeture.

## 2. Cartographie des Fichiers et Algorithmes

### `worker_api.py` (v6.41.12.1)
Serveur hybride ASGI/WSGI (`Starlette` + `WSGIMiddleware(Flask)` via `uvicorn`) exposé sur le port **5000**, consommant les constantes SSOT `echo_constants` depuis `/app/echo_libs` (repli relatif `../14-owui-libs` hors conteneur) avec repli local `TERMINAL_SESSION_PREFIX_SSH = "ssht_"`.
- **Authentification SSH Éphémère (`_prepare_ssh_auth`, `_normalize_ssh_private_key`)** : Valide `host`/`user` (`_SSH_IDENT_RE`) et `port` (`1..65535`), écrit `id_key` et `id_key-cert.pub` en `0600` et configure `UserKnownHostsFile={ssh_tmp_dir}/known_hosts` avec `StrictHostKeyChecking=accept-new` dans `/tmp/echo_ssh_term_*`, et injecte le mot de passe ou la passphrase via `sshpass -e` et `env["SSHPASS"]` (`spawn_env["HOME"]` pointant sur le répertoire temporaire de session `self._ssh_tmp_dir` pour l'exécution sous `read_only: true`).
- **`TerminalSession` & `TerminalSessionManager`** :
  - Gère exclusivement `mode="ssh"` avec `agent_locked = True` forcé au démarrage et identifiant `ssht_<hex12>`.
  - Contrôle les quotas sur sessions actives (`TERMINAL_MAX_SSH_PER_CHAT`, `TERMINAL_MAX_GLOBAL` $\rightarrow$ HTTP `429` `terminal_quota_exceeded`), évince les sessions mortes (`TERMINAL_DEAD_RETENTION_SEC`) ou inactives (`TERMINAL_SSH_IDLE_TTL_SEC`) hors `exec_in_progress`, et nettoie `self._ssh_tmp_dir` à `terminate()`.
  - Ouvre un PTY Linux natif (`pty.openpty()`, `termios.TIOCSWINSZ`, `fcntl.O_NONBLOCK`, `os.setsid()` + `TIOCSCTTY`, contrôle de survie 50 ms) avec fallback portable multi-plateforme pour les tests sans PTY.
- **Contrat HTTP & WebSocket (port 5000)** :
  - `GET /health` $\rightarrow$ `{"status": "ok"}`.
  - `GET /api/config` $\rightarrow$ `{"features": {"terminal": True, "desktop": False}}`.
  - `GET /openapi.json` $\rightarrow$ spécification OpenAPI `3.1.0` (`title: "ECHO Client Worker"`, `version: "6.28.0.1"`).
  - `GET /api/terminals`, `POST /api/terminals` (rejette `mode != "ssh"` en HTTP `400`, exige `ssh_config`), `GET /api/terminals/{session_id}`, `GET /api/terminals/{session_id}/buffer`, `POST /api/terminals/{session_id}/input` (23 signaux `_TERMINAL_SIGNAL_MAP` + `signal_repeat` `1..100`), `PATCH /api/terminals/{session_id}/lock`, `DELETE /api/terminals/{session_id}`.
  - `POST /api/terminals/{session_id}/exec` (ASGI non-bloquant avec sentinelle OSC 777 `\033]777;echo_done;{token};%d\007`).
  - `WS /api/terminals/{session_id}` (protocole JSON `auth`/`chat`/`resize`/`ping`/`activity`/`ack` + trames `output` avec curseur et streaming binaire via `threading.Condition`).

### `Dockerfile` (v6.29.0.1)
Image basée sur `FROM echo-python-base:latest`, installant `openssh-client` et `sshpass` via `apt-get` (`--no-install-recommends`) ainsi que `flask` (`PIP_BREAK_SYSTEM_PACKAGES=1 pip install flask`), copiant `worker_api.py` vers `/app/app.py`, définissant `ENV HOME=/tmp` pour l'exécution sous `read_only: true` et exposant le port `5000` (`CMD ["python", "/app/app.py"]`).

## 3. Dépendances Logiques
- Invoqué par Open WebUI (`routers/terminals.py` et outils terminaux SSH) pour toutes les sessions terminales `mode="ssh"` (`ssht_*`).
- Aucune dépendance aux volumes de données utilisateur ni à `21-docker-coding-worker`.
