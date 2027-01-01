# 🌌 ECHO Framework - Connaissance Sémantique : `25-docker-download-broker`

> **ATTENTION AGENTS** : Ce document est la base de connaissances sémantique exclusive du dossier `25-docker-download-broker`. Il complète les règles globales définies dans le `AGENTS.md` à la racine.

## 1. Rôle du Dossier

Ce dossier contient le service **ECHO Download Broker**. C'est un démon asynchrone de surveillance du système de fichiers (Drop-Zone) chargé d'ingérer atomiquement dans le Vault Utilisateur et le Registre SQLite les fichiers produits par le **N8N Worker**, téléchargés par le **Browser Worker** (Playwright) ou récupérés par le **MCP Broker** (Microsoft 365 / Google Workspace).

## 2. Cartographie des Fichiers et Algorithmes

### `download_broker.py` (v7.0.0.1)
Démon Python asynchrone exécutant une boucle de scrutation (`_POLL_INTERVAL_SECONDS = 3`).
- **Heartbeat & Healthcheck Docker** : Purge `/tmp/download_broker.heartbeat` au démarrage de `main()` (`_clear_heartbeat`) pour éviter tout faux positif résiduel après redémarrage, puis rafraîchit ce fichier avec le PID courant (`_touch_heartbeat`) après chaque exécution de `process_downloads()`, permettant au `healthcheck` de `stack-echo.yml` de vérifier une fraîcheur `< 30s` sans port TCP supplémentaire.
- **Garbage Collection des Branches Mortes** : Parcourt `/app/downloads/{uid}/{cid}` (en ignorant les répertoires système préfixés par `.` ou `_`) et supprime immédiatement (`shutil.rmtree`) tout répertoire de téléchargement dont le dossier de chat correspondant n'existe plus dans le Vault (`/app/backend/data/users/{uid}/chats/{cid}`).
- **Collecte des Flux N8N (`/n8n/{wf_id}/`), Browser (`/browser/`) & MCP (`/mcp/`)** :
  - Applique une **Sécurité MTime (`time.time() - st_mtime >= 3.0s`)** et ignore les fichiers `.part` pour garantir que l'écriture du fichier par N8N, Playwright ou le MCP Broker est totalement achevée.
  - Valide strictement les préfixes `fid` hexadécimaux de 8 caractères (`[0-9a-f]{8}` via `_extract_hex_fid_and_rest`) afin d'éviter toute troncature accidentelle de noms de fichiers contenant un underscore après 8 caractères quelconques (ex: `20261031_rapport.pdf`).
  - Déplace atomiquement (`shutil.move`) le fichier vers le Vault Global de l'utilisateur (`/users/{uid}/files/`) avec préfixage UUID anti-collision, et crée un **lien symbolique (`os.symlink`)** dans le dossier `files` du chat.
  - Enregistre la ressource dans la base SQLite de la session via `EchoStateManager.save_resource()` avec le nom d'origine sans préfixe `{fid}_` (`name`), le type `binary`, le MIME détecté par `get_gemini_mime()`, et le statut **`pending_ingestion`** (`FILE_INGESTION_STATUS['PENDING_INGESTION']`), tout en conservant `storage_path` préfixé sur disque.

### `Dockerfile` & `requirements.txt`
- Hérite de l'image mutualisée **`FROM echo-python-base:latest`** et monte en lecture seule `/opt/ECHO/owui-libs:/app/backend/echo_libs:ro`, avec bloc `LABEL` (`version="6.18.6.1"`) positionné tout en bas avant `CMD` et en-têtes `SPDX-License-Identifier: Apache-2.0`.

## 3. Dépendances Logiques
- Consomme les fichiers déposés dans le volume partagé `echo-download-broker-data` (`/app/downloads`) par `echo-browser-worker`, `echo-n8n-worker` et `echo-mcp-broker`.
- Alimente le pipeline d'ingestion (`new_context_filter.py` / `echo_ingestion.py`) via le statut `pending_ingestion` dans SQLite.
