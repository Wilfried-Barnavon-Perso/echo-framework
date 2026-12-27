<!--
Copyright (c) 2025-2026 Wilfried BARNAVON
SPDX-License-Identifier: Apache-2.0
version: 6.69.1.1
-->

# ECHO Sandbox — Référence `echo_libs_sandbox`

Guide de référence des bibliothèques injectées dans la sandbox d'exécution (`echo-coding-worker`).

## 1. Sources de référence

| Ressource | Emplacement / Appel | Version |
| :--- | :--- | :--- |
| Implémentation Python | `/echo_libs_sandbox/echo_monitor.py` | `v6.17.4.1` |
| Implémentation Node.js | `/echo_libs_sandbox/echo_monitor.js` | `v6.17.4.1` |
| Déclarations TypeScript | `/echo_libs_sandbox/echo_monitor.d.ts` | `v6.68.33.1` |
| Implémentation Go | `/echo_libs_sandbox/go/echomonitor/echomonitor.go` (`module echo/echomonitor`) | `v6.69.1.1` |
| Manuel opérationnel complet (côté ECHO) | `tool_advisor(target="code_and_files")` (`14-owui-libs/tool_guides/code_and_files.md`) | — |

`/echo_libs_sandbox` est injecté dans `PYTHONPATH` et `NODE_PATH`.

## 2. Montages et variables d'environnement

### Montages

| Chemin | Mode | Rôle |
| :--- | :--- | :--- |
| `/sandbox` | RW | Répertoire courant d'exécution. Sous Sous-Agent (`sub_sid`), le répertoire courant initial est `/sandbox/<sub_sid>` avec `/sandbox` complet monté. |
| `/.deps` | RW | Dépendances installées (`pip`, `npm`, `go`). |
| `/main` | RO | Données principales exposées en lecture seule. |
| `/plans` | RO | Plans exposés en lecture seule. |
| `/generated` | RO | Fichiers générés exposés en lecture seule. |
| `/files` | RO | Fichiers attachés exposés en lecture seule. |
| `/browserviews` | RO | Vues navigateur exposées en lecture seule. |
| `/echo_libs_sandbox` | RO | Bibliothèques sandbox (`echo_monitor`). |

### Variables d'environnement

| Variable | Défaut | Rôle |
| :--- | :--- | :--- |
| `ECHO_APP_UDS` | `/run/echo_app/http.sock` | Socket Unix (`AF_UNIX`) destiné au serveur applicatif sandbox. |
| `ECHO_APP_PORT` | `8000` (côté lib) / port éphémère alloué par le worker | Port TCP de repli (`127.0.0.1`) si aucun UDS n'est actif. |
| `ECHO_IPC_SOCK` | `/run/echo_ipc.sock` | Socket IPC (`AF_UNIX` ou `tcp://host:port`) vers le worker. |
| `ECHO_RUN_ID` | — | Identifiant d'exécution attribué par le worker. |

## 3. API `echo_monitor` et cycle de vie

> L'ancien `BidiRouter` (`push_ready`, `get_ui_requests` sur `srcdoc`/`postMessage`) a été supprimé en `v6.17.4.1`. La communication bidirectionnelle passe désormais par un serveur web local (HTTP/REST, SSE streaming, WebSockets full-duplex) exposé via `expose_app()`. Sur le bus IPC `ECHO_IPC_SOCK`, seul le signal descendant `window_closed` transite.

### Signatures publiques

Les paramètres et valeurs par défaut sont alignés entre `echo_monitor.py`, `echo_monitor.js` et `echo_monitor.d.ts` :

- `display(html_content, title="ECHO Sandbox Monitor", width="100%", height="400px", window_id="default") -> None`
  Envoie un contenu HTML brut (UTF-8 binaire) pour affichage statique.
- `expose_app(target=None, title="Application Sandbox", width="100%", height="600px", window_id="default", health_path="/", wait_timeout=15.0, block=True) -> str`
  Attend que le serveur local (`target` explicite, sinon `get_app_uds()` puis `get_app_port()`) accepte les connexions, le déclare auprès du Hub, puis bloque si `block=True`. Retourne la cible résolue (`uds:...` ou `tcp:...`).
  - JS/TS : accepte soit un objet `ExposeAppOptions`, soit les arguments positionnels ; retourne `Promise<string>`.
- `get_app_uds() -> str` : retourne `ECHO_APP_UDS` ou `/run/echo_app/http.sock`.
- `get_app_port() -> int` : retourne `ECHO_APP_PORT` ou `8000`.
- `wait_until_closed(window_id="default") -> None`
  Bloque jusqu'à réception de `window_closed` pour `window_id` ou fermeture du socket IPC. (JS/TS : retourne `Promise<void>`.)
- `is_window_closed(window_id="default") -> bool`
  Indique si `window_id` est fermée ou si le socket IPC a atteint EOF.
- `send_ipc_frame(meta, binary=None) -> None`
  Émet une trame binaire `[uint32 BE meta_len][uint32 BE bin_len][JSON meta][Raw binary]` sur `ECHO_IPC_SOCK`.

#### Signatures Go (`import "echo/echomonitor"`)

Module stdlib pure dans `/echo_libs_sandbox/go/echomonitor`. Avec `manage_sandbox`, la résolution `go.mod` (`require echo/echomonitor v0.0.0` + `replace echo/echomonitor => /echo_libs_sandbox/go/echomonitor`) est ajoutée automatiquement ; en `manage_terminal`, la déclarer explicitement dans `go.mod`.

- `Display(htmlContent string, opts ...DisplayOptions) error`
- `ExposeApp(opts ...ExposeAppOptions) (string, error)` (`Block` vaut `true` par défaut ; passer `Block: echomonitor.BoolPtr(false)` pour un appel non bloquant)
- `GetAppUDS() string`
- `GetAppPort() int`
- `WaitUntilClosed(windowID ...string) error`
- `IsWindowClosed(windowID ...string) bool`
- `SendIPCFrame(meta map[string]any, binaryData []byte) error`
- `BoolPtr(v bool) *bool`

### Modèles d'exécution

- **Pattern A (`display`)** : rendu HTML statique uniquement. Lancer avec `manage_sandbox(action="run", ..., background=False)`.
- **Pattern B (`expose_app`)** : serveur web interactif (HTTP/SSE/WebSocket). Lancer **obligatoirement** avec `manage_sandbox(action="run", ..., background=True)` (sinon refus pré-vol `daemon_requires_background`).
  - **TTL d'inactivité** : `1800s` (renouvelé sur activité proxy).
  - **Plafond absolu** : `4h` (`14400s`).
  - **Blocage** : `block=True` par défaut bloque jusqu'à fermeture de la fenêtre. Pour une boucle personnalisée, passer `block=False` puis utiliser `wait_until_closed(window_id)` ou `is_window_closed(window_id)`.
  - **Fermeture** : délai de grâce de `3s` pour libérer les ressources avant arrêt.

### Contrainte `Origin: null` et helpers frontend

L'application est rendue dans une `iframe` sandboxée **sans** `allow-same-origin` (`Origin: null`).

- Un polyfill RAM éphémère couvre `localStorage` et `sessionStorage` ; les données sont perdues au rechargement.
- Toute persistance durable **DOIT** résider côté serveur dans `/sandbox` (SQLite, JSON, fichiers).
- Helpers injectés côté navigateur :
  - `window.echoAppUrl(path)` : construit une URL HTTP(S) relative au proxy de l'application.
  - `window.echoWsUrl(path)` : construit une URL WebSocket (`ws://`/`wss://`) relative au proxy de l'application.

## 4. Exemples minimaux

### Python (`FastAPI` + `uvicorn` sur UDS)

```python
import os
import threading
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
import echo_monitor

app = FastAPI()

@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return "<h1>App active</h1><script>fetch(window.echoAppUrl('/api/ping'))</script>"

@app.get("/api/ping")
def ping() -> dict:
    return {"ok": True}

def main() -> None:
    uds_path = echo_monitor.get_app_uds()
    if os.path.exists(uds_path):
        os.unlink(uds_path)

    config = uvicorn.Config(app, uds=uds_path, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # block=True par défaut : bloque jusqu'à fermeture de la fenêtre.
    echo_monitor.expose_app(title="Mon App", window_id="app_main")
    server.should_exit = True
    thread.join(timeout=2.0)

if __name__ == "__main__":
    main()
```

### Node.js / TypeScript (`express` + `http` + `ws` sur UDS)

```js
const fs = require('fs');
const http = require('http');
const express = require('express');
const { WebSocketServer } = require('ws');
const echoMonitor = require('echo_monitor');

async function main() {
    const app = express();
    app.get('/', (_req, res) => {
        res.send('<h1>App active</h1>');
    });

    const server = http.createServer(app);
    const wss = new WebSocketServer({ server, path: '/ws' });
    wss.on('connection', (ws) => {
        ws.send(JSON.stringify({ ok: true }));
    });

    const udsPath = echoMonitor.get_app_uds();
    if (fs.existsSync(udsPath)) {
        fs.unlinkSync(udsPath);
    }

    await new Promise((resolve) => server.listen(udsPath, resolve));
    // block=true par défaut : bloque jusqu'à fermeture de la fenêtre.
    await echoMonitor.expose_app({ title: 'Mon App', window_id: 'app_main' });

    wss.close();
    server.close();
}

main().catch((err) => {
    console.error(err);
    process.exit(1);
});
```

### Go (`net/http` sur UDS)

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
