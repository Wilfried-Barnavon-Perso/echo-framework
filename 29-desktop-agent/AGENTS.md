# 🖥️ 29-desktop-agent — Agent Souverain Windows 11 (ECHO Remote Desktop B2)

> **Règle d'Architecture** : Ce dossier contient la source Go pure (`CGO_ENABLED=0`) de l'agent client Windows 11 d'ECHO Remote Desktop (`EchoDesktopAgent-Setup.exe`). Aucun binaire `.exe` ni artefact `dist/` ne doit être commité dans Git (`.gitignore`).

- **Version composant** : `6.39.0.1` (`AGENT_VERSION`), module Go `echo-desktop-agent` (`go 1.24.0`, cross-compilation native Linux → Windows).
- **Dépendances pur Go (`go.mod`)** : `github.com/gorilla/websocket`, `golang.org/x/sys`, `github.com/go-ole/go-ole`, `github.com/moutend/go-wca`.
- **Ressources embarquées & PE COFF** : package `internal/assets/` (`assets.go`, `echo-tray.png` 32×32 RGBA, `echo-desktop.ico` 6 tailles 16..256 px) et objet COFF x64 `cmd/echo-desktop-agent/rsrc_windows_amd64.syso` (`RT_ICON`, `RT_GROUP_ICON`, `RT_VERSION` `VS_VERSION_INFO`, `RT_MANIFEST` `asInvoker` + `PerMonitorV2`) générés via `.tmp_audit/gen_desktop_agent_icon.py`.

---

## 1. Chaîne d'Installation, Sécurité & Identité

- **Auto-installateur unique** (`cmd/echo-desktop-agent/main.go`, `internal/installer/installer_windows.go`) : lancé hors `%LOCALAPPDATA%\ECHO\DesktopAgent\`, l'exécutable s'installe sans privilèges administrateur, enregistre le schéma `echo-desktop://` et la désinstallation propre dans `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\EchoDesktopAgent`, crée le raccourci Menu Démarrer, configure le démarrage automatique (`HKCU\...\Run`), consomme puis **supprime** `echo-pairing.json` voisin si présent, et relance l'instance installée. Expose `UninstallSelf()` (`--uninstall`) et `UninstallFromRunningInstance()` (partageant `uninstallCore()` sans deadlock IPC pour la désinstallation directe depuis le System Tray).
- **IPC loopback local** (`internal/installer/ipc.go`) : serveur TCP `127.0.0.1:0` authentifié par nonce (`ipc.json`) permettant à `--pair "echo-desktop://..."` et `--uninstall` de piloter l'instance System Tray déjà active.
- **Stockage DPAPI** (`internal/credentials/`) : échange `POST /echo/v1/desktop/agent/exchange` (`ecp_v1` → `ecd_v1`) puis scellement local via Windows DPAPI (`CryptProtectData`/`CryptUnprotectData` sous `crypt32.dll`, `credentials.dpapi`).

## 2. Protocole WSS, Verrouillage 3 Modes & Multimédia

- **Protocole WSS sortant** (`internal/protocol/client.go`) : tunnel `WSS /echo/v1/desktop/agent/connect` (`hello` → `ready`, `ping`/`pong`, `state_sync`, backpressure `frameAck` par crédit `window`).
- **Double verrouillage local** : l'agent force `mode = private` à chaque reconnexion et sur le raccourci global kill-switch **`Ctrl+Alt+Shift+P`** (`RegisterHotKey`), et valide localement chaque `rpc_req` (`private` → HTTP `423` `desktop_private` ; `observe` → autorise uniquement `screenshot`, `list_monitors`, `select_monitor`, `capture_audio`, bloque toute action mutante en `desktop_observe_only`).
- **Codes de fermeture WebSocket** : `4001` (jeton invalide ou expiré après 90 jours d'inactivité) et `4003` (révoqué — purge DPAPI) stoppent la reconnexion et notifient l'utilisateur pour ré-appairage.
- **Capture & Zoom HD** (`internal/capture/`) : énumération multi-moniteurs DPI-aware (`PER_MONITOR_AWARE_V2`), capture GDI `BitBlt` avec curseur, et recadrage natif avant redimensionnement via `region: [x1, y1, x2, y2]` (`0..1000`) sur `screenshot`.
- **Vidéo binaire `0x01`** (`internal/video/`) : détection des encodeurs H.264 si `ffmpeg` est présent sur l'hôte (`h264_nvenc`, `h264_qsv`, `h264_amf`, `libx264`) avec conversion Annex-B → AVCC (`avcC`) compatible WebCodecs `FrameCanvas.svelte`, et repli universel pur Go en tuiles JPEG dirty-rect (`64×64`).
- **Audio WASAPI loopback** (`internal/audio/`) : strictement à la demande (`capture_audio` 1..20 s en WAV PCM 16 kHz mono pur Go ; flux live WebM/Opus `0x02` sur `audio_start`/`audio_stop` via `ffmpeg`).
- **Entrées HID** (`internal/input/`) : injection Win32 `SendInput` (souris absolue multi-moniteurs, `scrollX`/`scrollY`, table `KeyboardEvent.code` + `KEYEVENTF_UNICODE`, presse-papiers `CF_UNICODETEXT`, `release`).
- **System Tray Win32** (`internal/tray/tray_windows.go`) : icône ECHO 32×32 + pastille d'état dynamique (`createEchoStatusIcon` depuis `assets.TrayLogoPNG`), bascule locale `Déconnecter / Privé / Observation / Pilotage`, sélection d'écran, dialogue **Appairer / Ré-appairer…** (icône EXE + libellés clarifiés), démarrage auto, et action **Désinstaller ECHO Desktop Agent…** (`confirmAndUninstall` via `MessageBoxW`, `UninstallFromRunningInstance()`, arrêt UI via `wmDoQuit`).

## 3. Build & Distribution Automatisée

- **Cross-compilation Docker** : `00-echo-scripts/echo-sync.sh` synchronise `29-desktop-agent/` vers `/opt/ECHO/desktop-agent` ; `01-config/stack-echo.yml` expose le contexte `desktop_agent` à `16-docker-echo-webui/Dockerfile` dont le stage `golang:1.24-alpine` (`desktop-agent-build`) génère `/app/static/desktop/EchoDesktopAgent-Setup.exe` + `manifest.json`.
- **Build local** : `.\29-desktop-agent\build-agent.ps1` (Windows) et `./29-desktop-agent/build-agent.sh` (Linux) génèrent `dist/EchoDesktopAgent-Setup.exe` (~6,90 Mo), `.sha256` et `manifest.json`.
