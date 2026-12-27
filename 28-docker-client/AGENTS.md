# 🌌 ECHO Framework - Connaissance Sémantique : `28-docker-client`

> **ATTENTION AGENTS** : Ce document est la base de connaissances sémantique exclusive du dossier `28-docker-client`. Il complète les règles globales définies dans le `AGENTS.md` à la racine.

## 1. Rôle du Dossier

Ce dossier contient le code source du **Client Worker (`echo-client`)**, conteneur isolé dédié aux connexions clientes sortantes (sessions terminales PTY **SSH** interactives, sessions **SFTP** asynchrones et protocoles sortants).
Contraintes architecturales :
- **Zero `bwrap`**, **Zero Node.js**, **Zero Data Science**.
- **Zero montage `echo-webui-data`** : aucune lecture ni écriture sur le stockage utilisateur/Codex d'Open WebUI.
- **Rootfs en lecture seule (`read_only: true`)** : seuls les répertoires temporaires sous `/tmp/echo_ssh_term_*` et `/tmp/echo_sftp_*` sont écrits pendant la durée de vie de chaque session puis supprimés à la fermeture.

## 2. Cartographie des Fichiers et Algorithmes

### `worker_api.py` (v6.69.0.1)
Serveur hybride ASGI/WSGI (`Starlette` + `WSGIMiddleware(Flask)` via `uvicorn`) exposé sur le port **5000**, consommant les constantes SSOT `echo_constants` et le codec PTY SSOT `echo_terminal_codec` (`v6.44.5.1` : 23 signaux, normalisation `\r` PTY, `detect_shell_profile`, `build_exec_payload`, `clean_exec_output`, `looks_like_prompt_tail`) depuis `/app/echo_libs` (repli relatif `../14-owui-libs` hors conteneur) avec replis locaux `TERMINAL_SESSION_PREFIX_SSH = "ssht_"`, `SSH_PROBE_TIMEOUT_SEC = 15.0` et `SFTP_*`.
- **Socle SSH Factorisé (`_validate_ssh_config`, `_prepare_ssh_auth`, `_normalize_ssh_private_key`, `_build_asyncssh_connect_kwargs`)** : Valide `host`/`user` (`_SSH_IDENT_RE`), `port` (`1..65535`), certificat requérant `private_key` et présence d'authentification (`private_key` ou `password`), puis prépare `id_key`, `id_key-cert.pub` en `0600` et `UserKnownHostsFile={ssh_tmp_dir}/known_hosts` (`StrictHostKeyChecking=accept-new`) pour les terminaux PTY (`sshpass -e`, `spawn_env["HOME"] = self._ssh_tmp_dir`) et fournit les paramètres factorisés `asyncssh` partagés entre `SftpSession` et le sondage de capacités.
- **`TerminalSession` & `TerminalSessionManager`** :
  - Gère exclusivement `mode="ssh"` (identifiant `ssht_<hex12>`). Le worker est pur sans verrou `agent_locked` ni route `PATCH /lock` (la matrice de droits `ssh_read`/`ssh_exec` est appliquée côté `echo-webui` via `identity.db`/`session.db`).
  - Contrôle les quotas sur sessions actives (`TERMINAL_MAX_SSH_PER_CHAT`, `TERMINAL_MAX_GLOBAL` $\rightarrow$ HTTP `429` `terminal_quota_exceeded`), évince les sessions mortes (`TERMINAL_DEAD_RETENTION_SEC`) ou inactives (`TERMINAL_SSH_IDLE_TTL_SEC`) hors `exec_in_progress`, et nettoie `self._ssh_tmp_dir` à `terminate()`.
  - Ouvre un PTY Linux natif (`pty.openpty()`, `termios.TIOCSWINSZ`, `fcntl.O_NONBLOCK`, `os.setsid()` + `TIOCSCTTY`, contrôle de survie 50 ms) avec fallback portable multi-plateforme pour les tests sans PTY.
- **`SftpSession` & `SftpSessionManager`** :
  - Sessions persistantes `sftp_<hex12>` sur `asyncssh` avec verrou `asyncio.Lock` isolé par event loop (`weakref.WeakKeyDictionary`), `known_hosts` TOFU dans `/tmp/echo_sftp_*`, pool réutilisé par `(user_id, chat_id, account_id)` si vivant et même `(host, port, user)`, contrôle d'ownership strict `(user_id, chat_id)` (HTTP `403` `forbidden` / `404` `not_found`), compteur `_active_ops` empêchant l'éviction `SFTP_IDLE_TTL_SEC` pendant un transfert, quotas `SFTP_MAX_PER_CHAT` / `SFTP_MAX_GLOBAL` (HTTP `429` `sftp_quota_exceeded`), `_validate_remote_path`, `_serialize_sftp_attrs` et `_map_sftp_exception`.
- **Contrat HTTP & WebSocket (port 5000)** :
  - `GET /health` $\rightarrow$ `{"status": "ok"}`.
  - `GET /api/config` $\rightarrow$ `{"features": {"terminal": True, "sftp": True, "desktop": False}}`.
  - `GET /openapi.json` $\rightarrow$ spécification OpenAPI `3.1.0` (`title: "ECHO Client Worker"`, `version: "6.43.14.1"`).
  - `POST /api/ssh/probe` $\rightarrow$ sonde active non-destructive SSH/SFTP via `_build_asyncssh_connect_kwargs` testant le sous-système SFTP (`conn.start_sftp_client()`) et l'ouverture d'un shell PTY interactif (`conn.create_process(term_type="xterm-256color")`) avec `api_ssh_probe` détectant `"shell"` sur bannière PTY sous `SSH_PROBE_TIMEOUT_SEC = 15.0`.
  - `GET /api/terminals`, `POST /api/terminals` (rejette `mode != "ssh"` en HTTP `400`, exige `ssh_config`, ignore `agent_locked`), `GET /api/terminals/{session_id}`, `GET /api/terminals/{session_id}/buffer`, `POST /api/terminals/{session_id}/input` (23 signaux `_TERMINAL_SIGNAL_MAP`, normalisation `\r` PTY dans `post_terminal_input` et `signal_repeat` `1..100`), `DELETE /api/terminals/{session_id}`.
  - `POST /api/terminals/{session_id}/exec` (`api_exec_terminal_endpoint`, ASGI non-bloquant avec normalisation `\r` PTY, profil `shell_profile` `auto`/`posix`/`cmd`/`powershell`/`raw` maintenant la session interactive via `echo_terminal_codec.py`, sentinelle OSC 777 `\033]777;echo_done;{token};%d\007`, et mode `raw` retournant `exit_code: None` + `still_running`).
  - `WS /api/terminals/{session_id}` (protocole JSON `auth`/`chat`/`resize`/`ping`/`activity`/`ack` avec verrouillage `not session.chat_id` sur handshake et messages `type="chat"` une fois `session.chat_id` fixé + trames `output` avec curseur et streaming binaire via `threading.Condition`).
  - **9 Routes ASGI Starlette SFTP** : `POST /api/sftp/connect`, `DELETE /api/sftp/{sftp_sid}`, `POST /api/sftp/{sftp_sid}/list`, `POST /api/sftp/{sftp_sid}/stat`, `POST /api/sftp/{sftp_sid}/mkdir`, `POST /api/sftp/{sftp_sid}/rename`, `POST /api/sftp/{sftp_sid}/delete`, `GET /api/sftp/{sftp_sid}/download` (streaming `StreamingResponse` avec `X-Remote-Path`/`X-File-Size`/`X-Remote-Mtime` et `409 sftp_is_directory`), `PUT /api/sftp/{sftp_sid}/upload` (streaming `request.stream()` rebufferisé par blocs de `SFTP_CHUNK_BYTES = 262144` avec paramètre `overwrite` et `409 sftp_already_exists`).

### `Dockerfile` (v6.43.14.1)
Image basée sur `FROM echo-python-base:latest`, installant `openssh-client` et `sshpass` via `apt-get` (`--no-install-recommends`) ainsi que `flask` et `asyncssh` (`PIP_BREAK_SYSTEM_PACKAGES=1 pip install flask asyncssh`), copiant `worker_api.py` vers `/app/app.py`, décrivant `ECHO Client Worker (SSH, SFTP & Outbound Protocols)`, définissant `ENV HOME=/tmp` pour l'exécution sous `read_only: true` et exposant le port `5000` (`CMD ["python", "/app/app.py"]`).

## 3. Dépendances Logiques
- Invoqué par Open WebUI (`echo_terminals.py`, `echo_sftp.py`, routeurs et outils SSH/SFTP) pour toutes les sessions terminales `mode="ssh"` (`ssht_*`) et transferts/opérations SFTP (`sftp_*`).
- Aucune dépendance aux volumes de données utilisateur ni à `21-docker-coding-worker`.
