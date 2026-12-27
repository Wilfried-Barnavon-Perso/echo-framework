---
domain_id: code_and_files
version: 6.69.3.1
updated_at: 2026-12-27
name: Registre Unifié, Explorateur de l'Espace Personnel & Sandbox d'Exécution de Code
description: Consultation du Registre Unifié (query_registry), lecture de fichiers (RAW, Consultation Multimédia, Image, Hash), exécution et supervision isolées de scripts Codex sandbox (.py / .js / .ts / .go / .sh via manage_sandbox), pilotage des terminaux interactifs Local/SSH/Windows (manage_terminal) et opérations SFTP distantes (manage_sftp).
tools: [query_registry, read_raw_file_content, consult_multimedia_file, show_image_to_user, get_file_metadata, calculate_file_hashes, manage_sandbox, manage_terminal, manage_sftp]
keywords: [registry, registre, file, fichier, code, execute, python, node, javascript, typescript, tsx, tsc, golang, go, gofmt, gcc, g++, bash, shell_script, shell, sandbox, ssh, sftp, windows, powershell, wint_, remote_console, terminal, certificate, certificat, echo_monitor, echomonitor, fastapi, websocket, expose_app, server, serveur_web, client_serveur, gui, ihm, interface_graphique, application_web, applications, webapp, uds, image, pdf, audio, video, multimedia, hash, sha256, metadata, probe, plans, generated, browserviews, docx, xlsx, pptx, office]
quickstarts:
  manage_sandbox: manage_sandbox(action='run'|'status'|'listen'|'kill', file_path=None, ...) — scripts (.py/.js/.ts/.go/.sh) et apps web/GUI (echo_monitor) ; voir tool_advisor('code_and_files').
  get_file_metadata: get_file_metadata(file_id) — taille, MIME, durée et FPS média.
  calculate_file_hashes: calculate_file_hashes(file_ids, algorithm='sha256') — empreintes SHA256/MD5.
  manage_terminal: manage_terminal(action='open'|'exec'|'read'|'write'|'close', mode='local'|'ssh'|'windows', ...) — session PTY.
  manage_sftp: manage_sftp(action='list'|'stat'|'download'|'upload'|'mkdir'|'rename'|'delete', account_id, remote_path, ...) — transfert SFTP.
---

# MANUEL OPÉRATIONNEL : REGISTRE UNIFIÉ, FICHIERS & SANDBOX DE CODE (`code_and_files`)

## 1. RÈGLE D'OR PROPRIOCEPTIVE : `query_registry` EN AMONT
Avant toute manipulation d'un fichier, d'un document Codex, d'un plan, d'un média généré ou d'un workflow N8N, Le Modèle **DOIT IMPÉRATIVEMENT** consulter `query_registry(resource_type=None, status=None, search_term=None, resource_id=None, workspace=None)` :
- **Types de ressources (`resource_type`) et Statuts valides (`status`)** :
  - Fichiers, Documents & Médias générés (`"codex"`, `"generated"`, `"media"`, `"binary"`, `"weburl"`) :
    - `"pending_ingestion"` : En attente d'ingestion au prochain tour.
    - `"put_in_context"` : Fichier injecté directement dans le contexte.
    - `"vectorized_sum_up"` : Résumé présent dans `<artifact id="AEC_smart_context">`, contenu détaillé interrogeable dans la Mémoire Vectorielle de la session (`search_sessions_context`).
    - `"indexed"` : Fichier enregistré (ID connu), consultable via les outils d'exploration de fichiers.
  - Captures et clips MP4 du Navigateur Autonome (`"browserview"`) : `"transient"` (temporaire, purgé en fin de session navigateur), `"retained"` (préservé sur disque).
  - Sessions terminales interactives (`"terminal"`) : `"active_unlocked"` (session active, écriture et fermeture autorisées au Modèle), `"active_locked"` (session active verrouillée en lecture seule : `read` autorisé, `write` et `close` bloqués), `"closed"` (session terminée).
  - Plans (`"plan"`) : `"proposed"`, `"executing"`, `"success"`, `"partial"`, `"failed"`, `"abandoned"`.
  - Workflows N8N de session (`"n8n_workflow"`) : `"ready"`, `"executing"`, `"error"`, `"deployed_as_<id>"` (filtrable par `status="deployed"` ou `status=None`).
  - Templates N8N globaux (`"n8n_template"`) : **Statique — NE PREND AUCUN STATUT** (Le Modèle DOIT toujours laisser `status=None`, sinon une erreur d'interruption est levée).
- `workspace` (`Optional[Literal["main", "plans", "generated"]]`) : Filtre optionnel par espace Codex.
- `resource_id` : Fournir l'ID exact pour inspecter la fiche complète d'une ressource unique.
- **Provenance de Branche (`provenance`)** : Pour toute ressource rattachée à la session, `query_registry` annote déterministement la provenance : `"branche active"` (associée à un message de l'arbre conversationnel vivant) ou `"hors branche active (production conservée)"` (produite lors d'une branche alternative ou sous un message supprimé, mais conservée sur disque conformément au principe de non-perte de production).

---

## 2. EXPLORATEUR DE L'ESPACE PERSONNEL
Seul `show_image_to_user(target, workspace=None)` accepte un paramètre `workspace` explicite. Les 4 autres outils (`consult_multimedia_file`, `read_raw_file_content`, `get_file_metadata`, `calculate_file_hashes`) prennent `file_id` (ou `file_ids`) résolu dans l'ordre : 1) par préfixe explicite (`"main/..."`, `"plans/..."`, `"generated/..."`, `"sandbox/..."`, `"browserviews/..."`, `"files/..."`) ou URN `codex:current:...`, 2) par ID Registre (`U_...`, `plan-...`, `dlg_img_...` ou ID hexadécimal 8 caractères), 3) par Nom de fichier dans le Registre, et 4) par Nom sur disque (`codex/main/`, `codex/plans/`, `codex/generated/`, `codex/sandbox/`, `browserviews/`, `files/`). Un Sous-Agent headless ciblant ses propres fichiers sandbox **DOIT** passer le préfixe `"sandbox/<sub_sid>/..."`.

### 2.1 Matrice de Sélection de l'Outil d'Exploration
| Besoin Opérationnel | Outil à Invoquer | Spécifications & Contraintes Critiques |
| :--- | :--- | :--- |
| **Extraction chirurgicale ciblée ou rapport descriptif horodaté d'un fichier / média brut (Texte, PDF, Image, Audio, Vidéo)** | `consult_multimedia_file(file_id, query=None, instruction=None, start_time=None, end_time=None, fps=None)` | Sonde multimodale (`MODEL_APOLLO`). Passer `query` pour une question ciblée (consolidation Map-Reduce si multi-segments), **OU** `instruction` (ou défaut) pour une transcription/description exhaustive horodatée (`query` et `instruction` sont **mutuellement exclusifs**). Les gros PDF, audio et vidéo > 30 Mo ou hors plafond temporel sont découpés automatiquement. `start_time`/`end_time` bornent l'extrait audio/vidéo ; `fps` règle la cadence d'échantillonnage vidéo. Appels parallélisables intra-tour sur fichiers ou plages distincts. |
| **Lecture brute de lignes ou d'octets** | `read_raw_file_content(file_id, start_line=1, end_line=100, output_mode="text", byte_offset=0)` | `output_mode` : `"text"`, `"base64"` (max `12 288` octets/appel) ou `"hex"` (max `8 192` octets/appel). **CONTRAINTE CRITIQUE** : `start_line`/`end_line` sont appliqués uniquement en `output_mode="text"` avec `byte_offset=0` et sont ignorés dès `byte_offset > 0` (lecture brute par offset). Limiter à ~100 lignes par appel en texte (max 16 Ko). Si un binaire lu en `"text"` est illisible, il est ABSOLUMENT INTERDIT de boucler : Le Modèle DOIT utiliser `consult_multimedia_file`. |
| **Afficher une image à L'Utilisateur** | `show_image_to_user(target, workspace=None)` | Rend toute image locale (par ID Registre, par Nom de fichier ou par `workspace="main"\|"plans"\|"generated"\|"sandbox"\|"browserviews"`) ou distante (`http(s)://`) dans une Iframe interactive intégrée au message destiné à L'Utilisateur. **Outil strictement réservé au Modèle principal** : son appel depuis un Sous-Agent headless est ABSOLUMENT INTERDIT (Le Sous-Agent DOIT restituer l'identifiant, le nom ou l'URL au Modèle principal qui exécute l'affichage). L'affichage visuel étant assuré nativement par l'Iframe du Système, il est ABSOLUMENT INTERDIT pour Le Modèle d'émettre une balise Markdown `![...](...)` ou un lien d'image redondant dans sa réponse. |
| **Métadonnées & Intégrité cryptographique** | `get_file_metadata(file_id)` / `calculate_file_hashes(file_ids, algorithm="sha256")` | `get_file_metadata` retourne taille, MIME, ainsi que la durée (`HH:MM:SS(.mmm)`) et le FPS natif / plafond `max_sampling_fps` pour les flux audio et vidéo. `calculate_file_hashes` accepte une liste `file_ids` et `algorithm` parmi `"sha256"`, `"md5"`, `"sha1"`, `"sha512"`, `"blake2b"`, `"crc32"`. |

- **Contrôle Temporel, FPS & Frontière RAG (`search_sessions_context`)** :
  - **Plage temporelle (`start_time`, `end_time`)** : Formats acceptés `"MM:SS"`, `"HH:MM:SS"`, `"HH:MM:SS.mmm"` ou secondes (`"90"`, `"12.5s"`, `12.5`). Un extrait unique est analysé en une passe sans Map-Reduce ni recouvrement.
  - **Cadence vidéo (`fps`)** : `1.0` par défaut, plage effective `[0.01 .. min(native_fps, 24.0)]` (arrondi à 2 décimales). Transmise simultanément par décimation FFmpeg (en segmentation) et par `videoMetadata.fps` sur les moteurs Gemini compatibles (`Gemini Code Assist`, `AI Studio`, `Vertex AI`), avec plafonnement automatique et avertissement en cas de dépassement.
  - **Compatibilité moteurs multimodaux & repli** : L'analyse `PDF`, `audio` et `vidéo` exige que `MODEL_APOLLO` (ou un palier de repli) pointe sur un moteur multimodal complet Gemini (`Gemini Code Assist`, `AI Studio`, `Vertex AI`) — `Ollama` et `OpenAI Compatible` ne couvrent que `text` et `image`. En cas d'échec média (`multimodal_analysis_error` ou `no_segments_extracted`), Le Modèle DOIT se replier sur `read_raw_file_content` (texte) ou un traitement Python en Sandbox (`manage_sandbox`).
  - **Stratégie recommandée en 2 temps** : Vérifier d'abord via `search_sessions_context(mode="semantic")` si le média est déjà vectorisé (ou effectuer une passe globale à `1 fps`), puis zoomer sur un court extrait `[start_time, end_time]` à haut FPS (`4` à `24`) pour inspecter un mouvement rapide ou du texte fugace.

---

## 3. SANDBOX D'EXÉCUTION DE CODE & TERMINAUX INTERACTIFS
- **Arbitrage `manage_sandbox` vs `manage_terminal`** :
  - **`manage_sandbox`** : À privilégier pour tout script `.py`, `.js`, `.ts`, `.go` ou `.sh` reproductible (`action="run"`), la supervision de processus (`action="status"|"listen"|"kill"`), le traitement de données ou une application web interactive déployée dans l'onglet **`Applications`**.
  - **`manage_terminal`** : Réservé aux sessions shell interactives visibles et partagées avec L'Utilisateur dans un onglet **`Terminal`**, pour les exécutions **Locales**, **SSH** distantes et **Windows PTY (PowerShell)**.

### 3.1 Séparation CRUD Fichiers (`Codex`) et Exécution (`Sandbox`)
Il est ABSOLUMENT INTERDIT de passer du code brut à `manage_sandbox`. Toute manipulation de fichier dans `/sandbox` DOIT passer par les outils du Codex avec `workspace="sandbox"` :
1. **Étape 1 — CRUD Fichiers (`workspace="sandbox"`)** :
   - Créer / Écrire : `create_codex(filename="script.py", content="...", commit_message="...", workspace="sandbox")`.
   - Importer depuis `files` / `main` / `generated` (local ou depuis un autre chat via `source_chat_id`) vers la Sandbox : `transfer_codex(source_path="...", source_workspace="...", destination_workspace="sandbox", mode="copy", source_chat_id=None)`.
   - Organiser l'arborescence Sandbox : `create_codex_directory(path="...", workspace="sandbox")` et `move_codex(source_path="...", destination_path="...", workspace="sandbox")`.
   - Lire : `read_codex(filename="script.py", workspace="sandbox")`.
   - Modifier : `edit_codex(filename="script.py", ..., workspace="sandbox")`.
   - Supprimer un fichier ou dossier : `delete_codex(filename="...", workspace="sandbox", recursive=True)` (`recursive=True` REQUIS si dossier non vide).
2. **Étape 2 — Exécuter le script** :
   - Le Modèle DOIT appeler `manage_sandbox(action="run", file_path="script.py", dependencies=None, timeout_sec=900, background=False)` (extensions supportées dans `workspace="sandbox"` : `.py`, `.js`, `.ts`, `.go` et `.sh` ; `timeout_sec` max `3600s` ; `dependencies` installe les paquets `pip`/`npm`/modules Go manquants dans `/.deps`). Sous un Sous-Agent (`sub_sid`), l'exécution démarre dans `/sandbox/<sub_sid>` tandis que `/sandbox` complet demeure monté : Le Sous-Agent PEUT invoquer `manage_sandbox(action="run", file_path="<peer_sid>/script.py")` (ou `<group_id>/script.py` en Phalange `phx_*`) et lire `/sandbox/<peer_sid>/...` ou `/sandbox/<group_id>/...` sans transiter par `codex/main`.
3. **Étape 3 — Promotion des livrables vers `main`** :
   - Le Modèle DOIT appeler `transfer_codex(source_path="...", source_workspace="sandbox", destination_workspace="main", mode="copy"|"move")` pour versionner sous Git et indexer dans le Registre Unifié les sorties finales destinées à L'Utilisateur (usage de `codex/main` comme SAS temporaire entre sous-agents **ABSOLUMENT INTERDIT**).
4. **Documents Office (`.docx`, `.xlsx`, `.pptx`) & PDF (`.pdf`)** :
   - La fabrication de documents Office et PDF s'effectue par script Python dans `workspace="sandbox"` via `python-docx`, `openpyxl`, `python-pptx` et `reportlab` (pré-installés dans `/sandbox`, voir sous-section **Environnement pré-installé & dépendances** en 3.2).
   - **Édition *in-place*** : Lorsqu'un modèle (`.docx`/`.xlsx`/`.pptx`) est fourni, Le Modèle DOIT le modifier en place plutôt que le recréer de zéro afin de préserver la mise en forme.
   - **Formules dynamiques** : Dans les classeurs `.xlsx` (`openpyxl`), privilégier les formules Excel dynamiques aux valeurs calculées en dur.
   - **Vérification avant promotion** : Effectuer une vérification structurelle par relecture pour `.docx`/`.xlsx`/`.pptx` (nombre de paragraphes, feuilles ou slides non vide, cohérence des chemins et des données) et une **inspection visuelle via `consult_multimedia_file`** pour tout `.pdf` généré, avant promotion vers `main` via `transfer_codex`.

### 3.2 Environnement Système, Quotas & Pilotage des Processus (`run_id`)
- **Points de montage du système de fichiers Sandbox** :
  - `/sandbox` (**Lecture & Écriture persistante**) : Répertoire de travail courant pour Le Modèle principal (sous un Sous-Agent `sub_sid`, le répertoire courant initial est `/sandbox/<sub_sid>` et `/sandbox` complet reste monté pour accéder directement aux fichiers des pairs via `/sandbox/<peer_sid>/...` et à l'espace collaboratif de sa Phalange via `/sandbox/<group_id>/...`).
  - `/main`, `/plans`, `/generated`, `/files`, `/browserviews` (**Lecture seule**) : Espaces Codex, fichiers téléversés par L'Utilisateur et captures de navigation web.
  - `/echo_libs_sandbox` (**Lecture seule**) : `echo_monitor.py`, `echo_monitor.js`, `echo_monitor.d.ts` (injectés dans `PYTHONPATH`/`NODE_PATH`), `go/echomonitor` (`module echo/echomonitor`) et le guide local `/echo_libs_sandbox/README.md`.
  - `/run/echo_app/http.sock` (**Socket Unix AF_UNIX** RW) : Canal serveur applicatif web (exposé via `ECHO_APP_UDS`, avec `ECHO_APP_PORT` comme port TCP local de repli et `ECHO_RUN_ID` pour l'identifiant d'exécution). Les librairies natives `echo_monitor` (Python et Node.js) sont pré-injectées dans l'environnement.

#### Environnement pré-installé & dépendances
- **Paquets Python 3.14 pré-installés** : `flask`, `flask-cors`, `requests`, `httpx`, `starlette`, `uvicorn`, `fastapi`, `websockets`, `wsproto`, `pandas`, `numpy`, `scipy`, `sympy`, `scikit-learn`, `statsmodels`, `yfinance`, `beautifulsoup4`, `lxml`, `html5lib`, `openpyxl`, `python-docx`, `python-pptx`, `PyPDF2`, `pdfplumber`, `Pillow`, `regex`, `mgzip`, `orjson`, `pybase64`, `networkx`, `matplotlib`, `seaborn`, `plotly`, `bokeh`, `sqlalchemy`, `cryptography`, `pydantic`, `tabulate`, `pyyaml`, `tqdm`, `reportlab`, `imageio-ffmpeg`, `pydub`, `audioop-lts` (backport `audioop` requis par `pydub` sous Python 3.14) (ainsi que `echo_monitor`).
- **Modules Node.js 22 globaux pré-installés** : `ws`, `express`, `axios`, `cheerio`, `js-yaml`, `lodash`, `papaparse`, `mathjs`, `zod`, `dotenv`, `moment`, `typescript` (`tsc`), `tsx`, `@types/node` (ainsi que `echo_monitor` et ses déclarations typées `echo_monitor.d.ts`).
- **Toolchain Go 1.27 pré-installée** : `go` (`go run`, `go build`, `gofmt`), caches isolés dans `/.deps/go` (`GOTOOLCHAIN=local`, `GOFLAGS=-modcacherw`), cross-compilation native d'exécutables autonomes sans SDK externe (ex. Windows : `CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -o app.exe .`, Linux/macOS) via script `.sh` ou terminal local, puis promotion du binaire livrable vers `main` via `transfer_codex`.
- **Utilitaires CLI disponibles** : `curl`, `jq`, `less`, `nano`, `ping`, `dig`/`nslookup`, `ffmpeg`, `bash`, `tar`, `gzip`, `gcc`, `g++`, `make`, `git`.
- **Règles impératives sur `dependencies` & paquets** :
  - Le paramètre `dependencies` concerne uniquement les paquets `pip` (pour `.py`), `npm` (pour `.js` et `.ts`, partagés dans `/.deps/node`) ou `go get` (pour `.go`, initialisant automatiquement `go.mod` si absent et stockant les modules dans `/.deps/go/pkg/mod`). Il n'est PAS supporté pour les scripts `.sh` (`dependency_unsupported_for_shell`), et toute dépendance vide ou commençant par `-` est rejetée (`dependency_install_failed`).
  - Le Modèle DOIT distinguer le nom du paquet `pip` du nom d'import Python (ex. `imageio-ffmpeg` → `import imageio_ffmpeg`).
  - L'installation de binaires système (`apt`/`apt-get`) depuis la Sandbox ou un terminal local est **ABSOLUMENT INTERDIT** (exécution non-privilégiée `nobody`, `uid=65534`, sans privilèges).
  - En cas d'erreur `dependency_install_failed`, Le Modèle DOIT lire le détail retourné (`stderr`/`stdout`) et adapter la requête ; relancer à l'identique est **ABSOLUMENT INTERDIT**.

#### Quotas, Modes d'exécution & Pilotage
- **Quotas & Isolation** : Chaque exécution est strictement isolée par `(user_id, chat_id, run_id)` (isolation stricte par session et par Sous-Agent), à raison d'un maximum de **4 processus simultanés par session** (`8` globalement).
- **Modes d'exécution de `manage_sandbox(action="run", ...)`** :
  - `background=False` (**défaut REQUIS pour les scripts standards sans serveur**) : Exécution synchrone bloquante restituant `output`, `error` et `run_id` à la terminaison. **INTERDIT** pour tout script invoquant `echo_monitor.expose_app()` (refus immédiat par garde pré-vol).
  - `background=True` (**OBLIGATOIRE pour tout serveur `echo_monitor.expose_app()` ou calcul long**) : Démarre le processus en tâche de fond, exécute une **Readiness Probe** (jusqu'à `8s` pour réception du signal `ready` ou détection de crash précoce avec remontée `stderr`/`exit_code`), maintient le pont applicatif UI ↔ Sandbox actif, et retourne immédiatement `run_id`, `pid`, `ui_ready`, `window_ids` et `idle_ttl_sec`.
  - **Durée de vie & TTL** : Un processus détaché avec `echo_monitor.expose_app()` est soumis à un **TTL d'inactivité de `1800s` (30 min)** renouvelé sur activité proxy et un **plafond absolu de `4h` (`14400s`)**.
- **Pilotage via `manage_sandbox(action="status"|"listen"|"kill", run_id=None, wait_sec=0)`** :
  - **Périmètre exclusif Sandbox** : `manage_sandbox` (`status`, `listen`, `kill`) pilote exclusivement les processus Sandbox (`run_*`) ; l'arrêt d'une exécution asynchrone ou d'un démon N8N **DOIT** utiliser `manage_n8n_workflow(action="stop", ...)`.
  - **Cloisonnement `sub_sid`** : Sous un Sous-Agent (`sub_sid`), l'accès aux processus est strictement cloisonné aux `run_id` possédés par ce Sous-Agent.
  - `action="status"` (défaut) : Liste tous les `run_id` actifs et récemment terminés de la session (ou détaille un `run_id` précis).
  - `action="listen"` : Récupère les nouvelles sorties incrémentales `stdout_chunk` / `stderr_chunk` du `run_id` (en attendant jusqu'à `wait_sec` secondes, max `60s`, si le processus est en cours). Si `run_id` est omis et qu'un unique processus actif existe, Le Système résout automatiquement ce `run_id`.
  - `action="kill"` : Détruit immédiatement le groupe de processus (`SIGKILL`) du `run_id` cible (ou tous les processus actifs possédés si `run_id` est omis).

### 3.3 Interfaces Interactives & Serveurs Web Temps Réel (`echo_monitor`)
Pour déployer une vue HTML statique ou un serveur applicatif web complet dans l'onglet natif **Applications**, Le Modèle DOIT utiliser `echo_monitor` (`import echo_monitor` en Python, `const echoMonitor = require('echo_monitor')` en Node.js, `import * as echoMonitor from 'echo_monitor'` en TypeScript ou `import "echo/echomonitor"` en Go — auto-résolu dans `go.mod` par `manage_sandbox` via `replace echo/echomonitor => /echo_libs_sandbox/go/echomonitor` ; en `manage_terminal`, déclarer explicitement `require echo/echomonitor v0.0.0` et `replace echo/echomonitor => /echo_libs_sandbox/go/echomonitor` dans `go.mod`).

> [!IMPORTANT]
> **INTERDICTION DE DÉLÉGATION MANUELLE À L'UTILISATEUR** :
> Il est ABSOLUMENT INTERDIT pour Le Modèle de demander à L'Utilisateur d'ouvrir un fichier local sur son poste, de lancer un serveur HTTP manuellement ou de copier-coller un JSON dans le chat.
> **Contrainte `Origin: null` & Polyfill Mémoire** : L'iframe de l'onglet **Applications** est sandboxée sans `allow-same-origin`. Un polyfill en RAM pour `localStorage` et `sessionStorage` est injecté automatiquement pour prévenir tout crash JS, mais son contenu est éphémère (perdu au rechargement). Toute persistance durable DOIT résider côté serveur dans `/sandbox` (SQLite, JSON ou fichiers via API).

#### Pattern A — Rendu Statique (`display`, `background=False`) :
- Adapté aux rapports HTML autonomes, graphiques statiques ou tableaux de bord sans serveur backend :
  ```python
  import echo_monitor

  echo_monitor.display(html, title="Rapport Statique", window_id="report_main")
  ```
- Exécuté en mode synchrone (`background=False`) : la vue est transmise à l'onglet **Applications** et le statut passe à `completed` à la fin du script.

#### Pattern B — Application Web Interactive (`expose_app`, `background=True` obligatoire) :
- Pour les applications web interactives multi-routes, APIs REST/SSE, formulaires persistants, assets multi-fichiers (`<img src="...">`, CSS, JS dans `/sandbox`) et WebSockets natifs (FastAPI/Uvicorn, Flask, Express/ws, etc. — voir aussi le guide local `/echo_libs_sandbox/README.md`) :
  - **Python** (`import echo_monitor`) :
    ```python
    import threading, uvicorn, echo_monitor
    threading.Thread(target=uvicorn.run, kwargs={"app": app, "uds": echo_monitor.get_app_uds()}, daemon=True).start()  # ou host="127.0.0.1", port=echo_monitor.get_app_port()
    echo_monitor.expose_app(title="Mon App", window_id="app_main")  # bloque par défaut (block=True)
    ```
  - **Node.js / TypeScript** (`require('echo_monitor')` / `import * as echoMonitor from 'echo_monitor'`) :
    ```js
    const fs = require('fs'), http = require('http'), express = require('express');
    const { WebSocketServer } = require('ws'), echoMonitor = require('echo_monitor');
    const app = express(), server = http.createServer(app);
    new WebSocketServer({ server, path: '/ws' });
    const uds = echoMonitor.get_app_uds();
    if (fs.existsSync(uds)) fs.unlinkSync(uds);
    server.listen(uds, async () => { await echoMonitor.expose_app({ title: "Mon App", window_id: "app_main" }); });  // bloque par défaut (block=true)
    ```
  - **Go** (`import "echo/echomonitor"`, `net/http` sur UDS) :
    ```go
    package main

    import (
        "fmt"
        "net"
        "net/http"
        "os"
        "echo/echomonitor"
    )

    func main() {
        uds := echomonitor.GetAppUDS()
        _ = os.Remove(uds)
        ln, err := net.Listen("unix", uds)
        if err != nil {
            panic(err)
        }
        defer ln.Close()
        mux := http.NewServeMux()
        mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
            fmt.Fprint(w, "<h1>App active</h1>")
        })
        go (&http.Server{Handler: mux}).Serve(ln)
        // Bloque par défaut jusqu'à fermeture de la fenêtre.
        _, _ = echomonitor.ExposeApp(echomonitor.ExposeAppOptions{Title: "Mon App", WindowID: "app_main"})
    }
    ```
- `expose_app()` bloque par défaut (`block=True`) jusqu'à fermeture de la fenêtre ; passer `block=False` puis appeler `wait_until_closed("app_main")` pour une boucle personnalisée.
- Les pages HTML servies PEUVENT utiliser des chemins relatifs ou `/...` (réécrits automatiquement côté serveur/DOM par `<base>`, réécriture des attributs `src`/`href`/`action`/`poster`, redirections `Location`, `fetch`, `XMLHttpRequest`, `EventSource` et `WebSocket` ; helpers explicites `window.echoAppUrl(path)` et `window.echoWsUrl(path)` disponibles).
- Lorsque L'Utilisateur ferme la vue **Applications**, `echo_monitor.is_window_closed("app_main")` retourne `True`, `wait_until_closed()` se débloque et le script dispose de `3 s` pour libérer ses ressources avant interruption forcée. Le Modèle PEUT appeler `manage_sandbox(action="listen", run_id=...)` pour suivre les journaux.
- Équivalents Go : `echomonitor.Display(...)`, `echomonitor.IsWindowClosed("app_main")`, `echomonitor.WaitUntilClosed("app_main")`, `Block: echomonitor.BoolPtr(false)`.

### 3.4 Pilotage Terminal Interactif & Exécution en Session PTY (`manage_terminal`)
- **Signature** : `manage_terminal(action, mode=None, account_id=None, device_id=None, session_id=None, name=None, command=None, signal_key=None, signal_repeat=1, append_newline=True, tail_lines=100, wait_ms=400, timeout_sec=900)` avec `action` $\in$ `{"exec", "open", "list", "read", "write", "close"}`.
- **Prérequis & Règle PTY Visible** : Exige une **conversation enregistrée** (si L'Utilisateur est en Conversation temporaire, lui demander de la sauvegarder d'abord via l'icône d'enregistrement en barre supérieure). Toute exécution `manage_terminal` s'opère exclusivement dans une **session PTY persistante et visible dans l'onglet `Terminal` de l'interface** (menu **`+`** → **`Console locale`** / **`Consoles SSH`** / **`Consoles PTY`**, avec bascule **`SSH | Split | SFTP`** sur console SSH ; aucune exécution cachée hors-PTY ; la session reste ouverte et interactive après `exec`) :
  - **Mode `local` (`term_*`)** : Shell local avec `/sandbox` en lecture/écriture et les espaces Codex en lecture seule, TTL d'inactivité **`7200s` (2 h)**.
  - **Mode `ssh` (`ssht_*`)** : Environnement SSH isolé en `read_only` **sans aucun accès aux volumes utilisateur ni au Codex**, TTL d'inactivité **`1800s` (30 min)**, gouverné par les droits granulaires effectifs du chat (`ssh_read` pour la lecture du tampon, `ssh_exec` pour `exec`/`write`). Chaque compte SSH du Coffre expose un profil shell configurable (`auto`, `posix`, `cmd`, `powershell`, `raw` ; défaut `auto` par détection bannière/prompt avec repli `posix`). Pour parcourir ou transférer des fichiers distants sans ouvrir de PTY ni consommer de contexte, utiliser `manage_sftp`.
  - **Mode `windows` (`wint_*`)** : Console PTY PowerShell 5.1 distante sur un poste Windows connecté via l'agent ECHO Desktop (canal binaire `0x04`), exigeant un poste en ligne en mode **`>= remote_console`** avec session Windows non verrouillée (`!session_locked`), TTL d'inactivité **`3600s` (1 h)**. Toute bascule du poste en `local_only`, verrouillage de session ou déconnexion clôt immédiatement ses terminaux `wint_*`.
- **Quotas, Tampon & Rétention Post-Mort** :
  - Plafonds : au plus **`2` terminaux locaux**, **`8` terminaux SSH** et **`4` terminaux Windows PTY** simultanés par conversation, et **`64` sessions actives globalement par service** (`terminal_quota_exceeded`, HTTP 429).
  - Tampon circulaire de **`256 Ko`** par PTY (`tail_lines` défaut `100`, max `500`) et rétention post-mort de **`300s` (5 min)** après fermeture du processus ; `action="list"` distingue explicitement `active_count` et `total_retained`.
- **Garde Headless & Droits Sous-Agents** :
  - `action="open"` et `action="exec"` sont **ABSOLUMENT INTERDITS** en contexte d'automatisation planifiée/CRON (`headless_forbidden`).
  - `manage_terminal` est autorisé aux Sous-Agents interactifs (bloqué uniquement en automatisation CRON sur `open`/`exec`). En mode `local`, la session démarre dans `/sandbox` racine de conversation (et non `/sandbox/<sub_sid>`).
1. **Exécution de commande dans un terminal visible (`action="exec"`)** :
   - `timeout_sec` est borné à `1..3600s` (défaut `900s`). Un seul `exec` concurrent par PTY est autorisé (`terminal_busy`, HTTP 409).
   - **Ciblage ou auto-ouverture** :
     - Si `session_id` est fourni, la commande s'exécute dans la session active désignée (et réactive son onglet UI).
     - Si `session_id` est omis, `mode` est déduit en `"windows"` si `device_id` est fourni, `"ssh"` si `account_id` est fourni, sinon `"local"`. Le Système réutilise en priorité une session active déverrouillée correspondante (même `mode` et même `account_id`/`device_id`), ou à défaut ouvre automatiquement un nouvel onglet **`Terminal`** dans l'interface (`opened_automatically=True`).
   - **Cas `mode="ssh"`** : Le Modèle DOIT préalablement appeler `list_identities(service="ssh")` pour identifier `account_id`. En cas d'auto-ouverture SSH, la session s'ouvre en **`🔒 Lecture seule` (`agent_locked=True`)** et `action="exec"` retourne immédiatement `terminal_locked` sans exécuter la commande tant que L'Utilisateur n'a pas déverrouillé l'onglet. En profil `raw` (appliances/shells sans wrapper), la détection de fin repose sur le prompt ou le silence et `action="exec"` retourne `exit_code: null` avec `still_running` (`true`/`false`).
   - **Cas `mode="windows"`** : `device_id` désigne le poste Windows cible (si `device_id` et `account_id` sont omis, le Système sélectionne automatiquement l'unique poste en ligne en mode `>= remote_console`, ou invite à appeler `list_desktop_devices`). Comme SSH, toute session `wint_*` s'ouvre en **`🔒 Lecture seule` (`agent_locked=True`)** : `action="exec"` retourne immédiatement `terminal_locked` tant que L'Utilisateur n'a pas déverrouillé l'onglet (`🔓 Agent autorisé`). Si Le Modèle souhaite accumuler plusieurs groupes d'instructions PowerShell multilignes et n'exécuter le tout qu'à la fermeture finale, il peut les encadrer explicitement par `. { ... }` (scope conservé) ou `& { ... }` (scope isolé).
2. **Ouverture manuelle de session terminale interactive (`action="open"`)** :
   - **Mode `local` vs `ssh` vs `windows`** : `mode` déduit automatiquement en `"windows"` si `device_id` est fourni, `"ssh"` si `account_id` est fourni, sinon `"local"`. En mode `"local"`, `account_id` et `device_id` sont interdits et la session s'ouvre **déverrouillée par défaut (`agent_locked=False`)**. En mode `"ssh"` (`account_id` obligatoire) et en mode `"windows"` (`device_id` optionnel s'il n'y a qu'un poste éligible), la session s'ouvre **verrouillée en lecture seule par défaut (`agent_locked=True`)**.
   - Ouvre automatiquement l'onglet **`Terminal`** dans l'interface utilisateur et enregistre la session dans `query_registry(resource_type="terminal")`.
3. **Liste, Lecture, Écriture & Fermeture (`list` | `read` | `write` | `close`)** :
   - `action="list"` : Restitue les sessions terminales de la conversation (`id`, `name`, `mode`, `target`, `alive`, `agent_locked`, `active_count`, `total_retained`), expose les cibles SSH du Vault, leur profil shell (`auto`/`posix`/`cmd`/`powershell`/`raw`) et leurs capacités connues (`capabilities.ssh` pour le shell CLI, `capabilities.sftp` pour SFTP, également visibles dans `query_registry`), et réconcilie le registre.
   - `action="read"` : Exige `session_id` et lit les `tail_lines` dernières lignes nettoyées sans séquences ANSI (`1..500`, défaut `100`). **Autorisé y compris lorsque la session est verrouillée (`agent_locked=True`)**.
   - `action="write"` : Exige `session_id` et (`command` non vide ou `signal_key` $\in$ `{"ctrl_a", "ctrl_c", "ctrl_d", "ctrl_e", "ctrl_l", "ctrl_r", "ctrl_u", "ctrl_z", "enter", "tab", "shift_tab", "esc", "backspace", "up", "down", "right", "left", "home", "end", "page_up", "page_down", "delete", "insert"}`), avec `append_newline=True` et `wait_ms` (`0..5000ms`, défaut `400ms`). Touches de navigation (flèches, home/end, page_up/page_down) via `signal_key` + `signal_repeat` (1..100) ; notation `^C`/`^M` dans `command` interdite (refusée).
   - `action="close"` : Exige `session_id` et ferme la session interactive. Le Modèle **NE DOIT PAS** fermer une session terminale en fin de tâche sauf demande explicite de L'Utilisateur : une session fermée est terminée définitivement et toute réouverture ultérieure en mode `ssh` ou `windows` recrée une session **verrouillée en lecture seule (`🔒 Lecture seule`)** qui bloquera toute commande tant que L'Utilisateur n'aura pas re-cliqué manuellement sur **`🔓 Agent autorisé`**.
4. **Codes d'Erreur Explicites, Procédure UI sous Verrou (`terminal_locked`) & MPSI** :
   - Codes d'erreur déterministes : `terminal_locked` (HTTP 423 sur `exec`/`write`/`close` ; `read` reste autorisé), `remote_permission_denied` (HTTP 423 sur `ssh_read`/`ssh_exec`), `terminal_busy` (HTTP 409 : un seul `exec` concurrent par PTY), `terminal_closed` (HTTP 409), `ssh_shell_unsupported` (HTTP 409 : shell interactif refusé par la cible SSH — basculer vers `manage_sftp` si `capabilities.sftp=True`), `terminal_quota_exceeded` (HTTP 429), `desktop_offline` (HTTP 409), `desktop_local_only` / `desktop_session_locked` (HTTP 423), `desktop_revoked`, `device_not_found` (`mode="windows"`), `not_found` (HTTP 404), `vault_account_not_found`, `vault_config_invalid`, `headless_forbidden` (automatisations CRON sur `open`/`exec`).
   - **Procédure UI exacte sur `terminal_locked`** : Le Modèle **NE DOIT PAS** tenter de contournement ; Le Modèle **DOIT** demander à L'Utilisateur de cliquer sur le bouton ambre **`🔒 Lecture seule`** situé **en haut à droite de l'en-tête de l'onglet `Terminal`** concerné pour le basculer sur **`🔓 Agent autorisé`** (un second clic reverrouille le terminal pour reprendre la main).
   - **Procédure UI exacte sur `vault_account_not_found` / `vault_config_invalid` (MPSI)** : Il est **ABSOLUMENT INTERDIT** de demander à L'Utilisateur un mot de passe, une clé privée ou un certificat SSH en clair dans le chat. Le Modèle DOIT orienter L'Utilisateur vers **`Espace de travail → Coffre & Identité → Serveurs SSH Distants`** (également accessible depuis le menu **`+`** de l'onglet **`Terminal`** via **`Configurer un hôte SSH…`**).

### 3.5 Transferts & Navigation SFTP (`manage_sftp`)
- **Signature** : `manage_sftp(action, account_id, remote_path=".", workspace="sandbox", local_path="", new_remote_path="", overwrite=False, parents=False, recursive=False)` avec `action` $\in$ `{"list", "stat", "download", "upload", "mkdir", "rename", "delete"}`.
- **Actions** :
  - `list` / `stat` : Explore un répertoire distant (`remote_path`, défaut `"."`) ou inspecte les métadonnées d'un chemin distant.
  - `download` / `upload` : Transfère un fichier (ou un répertoire complet avec `recursive=True`) en streaming direct entre le serveur SSH distant et Codex (`workspace="sandbox"` ou `"main"`, `local_path`, `overwrite=False`, `recursive=False`). Sans `recursive=True`, cibler un répertoire retourne `sftp_is_directory` (HTTP 409). En transfert récursif, si le répertoire cible existe déjà sous un nom différent (ou avec `/` final), le dossier source est placé en sous-dossier à l'intérieur (si son nom coïncide sans `/` final, il est mis à jour en place). Les liens symboliques et les dossiers `.git` sont ignorés lors des transferts récursifs. **Aucun contenu de fichier ne transite par le Modèle** : l'outil ne restitue que les métadonnées (`workspace/local_path`, `size_bytes`, `files_count`, `dirs_count`, `commit_hash`, `aec_event_id`). Sous un Sous-Agent, le téléchargement vers `sandbox` bloque également l'écriture dans le dossier privé `<peer_sid>/` d'un autre Sous-Agent connu (comme dans un autre dossier `phx_*`).
  - `mkdir` / `rename` / `delete` : Crée un répertoire (`parents=False`), renomme/déplace (`remote_path` -> `new_remote_path`) ou supprime une ressource distante (`recursive=False`).
- **Règles Clés & Garde-Fous** :
  - **Plafonds de transfert & listing** : `action="list"` est plafonné à **`500`** entrées. En transfert, les limites sont **`50 Mio`** par fichier (`500` fichiers / **`256 Mio`** total en récursif) vers `main`, et **`3 Gio`** par fichier (`500` fichiers / **`3 Gio`** total en récursif) vers `sandbox` (`file_too_large` / `too_many_files`, HTTP 413 au-delà). Codes de conflit : `file_already_exists` et `path_conflict` (HTTP 409).
  - **Droits granulaires par chat** : Exige les droits effectifs du chat (`sftp_ro` pour `list`, `stat`, `download` ; `sftp_rw` pour `upload`, `mkdir`, `rename`, `delete`), sinon retourne `remote_permission_denied` (HTTP 423) invitant L'Utilisateur à ajuster les permissions SSH/SFTP de la conversation.
  - **Garde Headless** : Tout appel `manage_sftp` est **ABSOLUMENT INTERDIT** en contexte d'automatisation planifiée/CRON (`headless_forbidden`).
  - **Capacités Hôte & Repli (`sftp_unsupported`)** : Les capacités connues par hôte (`capabilities.ssh` / `capabilities.sftp`) sont exposées par `manage_terminal(action="list")` et `query_registry`. Si un serveur n'expose pas le sous-système SFTP, `manage_sftp` retourne `sftp_unsupported` (HTTP 409 ; utiliser `manage_terminal` si `capabilities.ssh=True`).
  - **Ciblage & MPSI** : Utiliser `list_identities(service="ssh")` pour obtenir `account_id` ; ne jamais demander de secret SSH en clair.
