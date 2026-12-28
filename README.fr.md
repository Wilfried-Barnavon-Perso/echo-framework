[🇬🇧 English](README.md) | **🇫🇷 Français**

<div align="center">
  <img src="docs/logo-echo-full.png" alt="ECHO Framework Logo" width="350">

  # 🧠 ECHO Framework v6.69.13

  **Espace de Travail IA Agentique Auto-Hébergé & Multi-Moteurs sur Open WebUI**

  [![Version](https://img.shields.io/badge/version-6.69.13-8b5cf6.svg)](https://github.com/Wilfried-Barnavon-Perso/echo-framework/releases/latest)
  [![Open WebUI](https://img.shields.io/badge/Powered%20by-Open%20WebUI-4CAF50.svg)](#)
  [![Engines](https://img.shields.io/badge/Engines-Ollama%20%7C%20OpenAI--Compat%20%7C%20Gemini-0ea5e9.svg)](#moteurs-supportés)
  [![Docs](https://img.shields.io/badge/Docs-docs.echo--ai.eu-6366f1.svg)](https://docs.echo-ai.eu)
  [![License](https://img.shields.io/badge/license-Apache%202.0-purple.svg)](LICENSE)

  <sub>Double régime : composants ECHO sous **Apache License 2.0** (`LICENSE`) • interface `16-docker-echo-webui/` dérivée sous **Open WebUI License** (plafond par défaut de 50 utilisateurs max) • Attributions : `NOTICE`.</sub>

  *Branchez vos modèles locaux ou cloud — ajoutez l'exécution sandboxée, les outils MCP, la mémoire persistante et l'orchestration multi-agents.*
</div>

---

## 👋 Qu'est-ce qu'ECHO ?

**ECHO** (Espace Cognitif Heuristique Opérationnel) transforme Open WebUI en un **espace de travail IA agentique auto-hébergé et durci**.

Il est **agnostique vis-à-vis des moteurs** : fonctionnez 100 % en local avec **Ollama**, raccordez **n'importe quelle API compatible OpenAI**, ou branchez **Google Gemini** (AI Studio, Vertex AI, Code Assist) — et panachez-les librement par paliers via un orchestrateur unique (`EchoEngineRouter`). Aucun verrouillage fournisseur ni abonnement payant n'est requis.

ECHO opère comme un **Kernel** d'orchestration composé de pipes, de filtres et de workers Docker isolés : il couple vos LLMs à une exécution outillée structurée, une persistance SQLite multi-bases, la compaction de contexte long et un confinement noyau (`gVisor runsc`) pour l'exécution de code.

---

## 🔌 Moteurs Supportés

ECHO prend en charge **6 moteurs multi-instances** configurables depuis l'interface et routés dynamiquement sur des paliers logiques :

| Moteur | Périmètre | Multi-instances | Auth / Coût |
|---|---|---|---|
| **`ollama-client`** | LLMs locaux, STT / TTS / génération d'images optionnels | Jusqu'à 10 instances | Gratuit / 100 % local |
| **`openai-compat`** | Tout endpoint `/chat/completions` (vLLM, LiteLLM, OpenRouter, OpenAI, etc.) avec suivi des coûts PAYG et détection de contexte `models.dev` | Jusqu'à 10 instances | Local ou clé API |
| **`gemini-aistudio`** | API Google Gemini (AI Studio) | Unique | Clé API (palier gratuit ou PAYG) |
| **`gemini-vertex`** | Google Cloud Vertex AI | Jusqu'à 10 instances | OAuth GCP / PKCE |
| **`gemini-codeassist`** | Google Gemini Code Assist | Unique | OAuth Google |
| **`microsoft-edgetts`** | Synthèse vocale neuronale en streaming | Unique | Gratuit / sans clé API |

---

## 🏗️ Architecture Globale

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                BOUCLIER PÉRIMÉTRIQUE (COUCHE EDGE OPTIONNELLE)          │
│   WAF BunkerWeb (optionnel — TLS 1.3 PQC) • DNS Dynamique               │
│   ECHO Auth (SSO & MFA) • Admin Manager • User Manager (my.DOMAINE)     │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │
┌────────────────────────────────────▼────────────────────────────────────┐
│                        CORTEX (ECHO-UI / WEBUI)                         │
│   • Echo Orchestrator : 6 moteurs multi-instances (EchoEngineRouter),   │
│     SQLite v5 (isolation 4 bases + fils Side-Chat)                      │
│   • Routage par Paliers : 10 rôles modèles (escalade cognitive)         │
│   • Moteur de Contexte : Side-Chat, Bornes de Compaction, Artefacts AEC │
│   • Gouvernance : Traces OTel, Audit HMAC-SHA256, 12 évals sémantiques  │
│   • Window Manager & HUD : multi-chats, coûts PAYG & quotas, Codex UI   │
└──────────────────┬───────────────────────────────────┬──────────────────┘
                   │                                   │
 ┌─────────────────▼─────────────────┐   ┌─────────────▼─────────────────┐
 │    MÉMOIRE & ISOLATION DONNÉES    │   │      WORKERS D'EXÉCUTION      │
 │ • Qdrant local (Mémoire graduée)  │   │ • Coding Sandbox (gVisor runsc)│
 │ • Harrier-OSS 0.6B (GGUF F16)     │   │ • Embeddings WebGPU navigateur│
 │ • Codex Git multi-workspaces      │   │ • Browser Worker (Playwright) │
 │ • Identity Vault (AES-256-GCM)    │   │ • Moteur Workflows N8N        │
 │ • MCP Broker (Proxy HTTP natif)   │   │ • Pont Audio (STT & TTS)      │
 │ • Socket Proxy (echo-am-docker)   │   │ • Conseils Delphi & Phalanges │
 └───────────────────────────────────┘   └───────────────────────────────┘
```

---

## ✨ Fonctionnalités Clés

- 🔒 **Isolation & Sécurité Périmétrique** : Vos bases vectorielles (Qdrant), la séparation **SQLite v5** sur 4 bases (`webui.db`, `identity.db`, `session.db` et `engine-<moteur>.db` par utilisateur/session) et vos espaces Git restent sur votre machine à travers **12 conteneurs Docker core** — incluant un proxy L7 Deny-by-Default `echo-socket-proxy` (aucun montage direct de `docker.sock` sur l'administration) et un confinement noyau **`gVisor runsc` fail-closed** sur le worker de code. Inclut un IdP natif (**ECHO Auth** avec SSO & MFA/TOTP), un **Admin Manager** avec **sauvegardes chiffrées AEAD** automatisées, un **User Manager** self-service (`my.DOMAINE`, export de données & suppression de compte sous MFA) et une couche optionnelle **BunkerWeb WAF** (8 conteneurs, TLS 1.3 hybride post-quantique) pour l'exposition publique.
- 🔐 **Identity Vault (`AES-256-GCM` + `HKDF-SHA256`)** : Coffre-fort de secrets chiffré au repos avec dérivation de clé par utilisateur et liaison contextuelle `AAD`. Injecte les identifiants à la volée vers les serveurs MCP, les sessions SSH/SFTP et les workflows n8n sans jamais exposer les secrets en clair au modèle ni dans les journaux.
- 🪢 **Orchestration, Contexte Long & Side-Chat** : Routage dynamique sur 10 rôles modèles logiques avec bascule automatique (failover) et pilotage de l'effort de réflexion. Ouvrez des fils parallèles **Side-Chat** pour explorer une piste puis fusionnez le résultat en verbatim ou résumé. Naviguez dans les longues sessions via des **bornes interactives de compaction**, l'élagage transactionnel des branches mortes, le clonage et le fork.
- 💻 **Exécution Sandboxée (`gVisor runsc`), Applications Web, Terminaux & SFTP** : Exécutez Python 3.14, Node.js 22 / TypeScript, Go 1.27 et Bash sous **`gVisor runsc` fail-closed + Bubblewrap** (mode synchrone ou détaché en arrière-plan). Hébergez des applications web interactives derrière un proxy à tickets HMAC, ouvrez des **terminaux PTY Xterm.js** (local, SSH, ConPTY Windows) et effectuez des transferts **SSH/SFTP** récursifs par blocs.
- 🛠️ **MCP Broker, Navigateur Playwright, n8n & Bureau Distant** :
  - **MCP Broker** : Passerelle Model Context Protocol multi-comptes unifiant serveurs MCP locaux, résidents (Microsoft 365, Google Workspace, France Travail, Sirene) et distants avec isolation stricte par utilisateur.
  - **Browser Worker** : Automatisation Playwright asynchrone avec curseur visuel hors-DOM et ciblage visuel.
  - **Orchestrateur n8n** : Conception assistée, test en sandbox et déploiement de workflows n8n avec masquage automatique des secrets.
  - **Agent Bureau Distant Windows 11** : Agent Go avec streaming H.264/Opus, 6 modes d'autorisation contrôlés par l'humain (de la simple vue au contrôle agent, presse-papiers verrouillé par défaut) et console PowerShell ConPTY.
- 🧠 **Mémoire Long-Terme Graduée & Embeddings Locaux** : Structure les préférences, apprentissages opérationnels et styles rédactionnels dans 3 registres hiérarchisés par importance (niveaux 1 à 5) avec consolidation automatique. Prend en charge les embeddings **WebGPU/WASM** dans le navigateur, relayés côté serveur par **Harrier-OSS-v1-0.6B** sous `llama.cpp` et Qdrant local.
- 🏛️ **Conseils Multi-Agents, Éditeur Codex & Window Manager** : Lancez des tables rondes parallèles **Delphi V2** et des **Phalanges** multi-niveaux. Éditez vos fichiers dans l'éditeur **CodeMirror 6 Codex** sur 5 espaces (`main`, `plans`, `generated`, `sandbox`, `files`) avec pré-validation Diff, visionneuse hexadécimale, prévisualisation multimédia et export `.zip` en streaming. Travaillez en multi-fenêtres (chats & navigateurs) avec **EchoWM**, suivi d'activité temps réel, **Calendrier / Automatisations / Boîte de réception** et **HUD contexte, coûts PAYG & quotas** adossé à 82 outils chargés à la demande par Tool Packs.
- 👥 **Canaux ECHO Multi-Utilisateurs** : Salons collaboratifs jusqu'à 8 participants avec orchestration partagée `@Écho #0` et assistants privés individuels (`Écho #k`) alimentés par le quota moteur propre à chaque membre.
- 📊 **Observabilité, Audit & Évaluations** : Suivi des coûts PAYG multi-devises (`models.dev` + taux BCE), export OpenTelemetry opt-in, journaux d'audit chaînés **HMAC-SHA256**, **12 évaluations sémantiques intégrées** dans la console Admin et pont SSH éphémère pour **Promptfoo** / **`inspect_ai`**.
- 🌐 **Internationalisation 6 Langues** : Interface, portails (`auth`, `my`, `am`), statuts et réponses serveur localisés en **FR / EN / ES / DE / IT / PT** depuis un catalogue unique (`14-owui-libs/locales/`).

---

## 🖼️ Aperçu Visuel

<div align="center">
  <a href="_assets/videos/echo_demo_square_1080x1080_fr.mp4">
    <img src="_assets/videos/echo_demo_teaser_15s_square_fr.gif" alt="ECHO Framework — Démo 75s (cliquer pour voir avec audio)" width="460">
  </a>
  <br>
  <sub><b>▶ <a href="_assets/videos/echo_demo_square_1080x1080_fr.mp4">Voir la démo complète FR avec audio (75s, 9,2 Mo)</a></b> • <a href="_assets/videos/echo_demo_square_1080x1080.mp4">Version EN (67s, 8,3 Mo)</a></sub>
</div>

<br>

<div align="center">
  <table>
    <tr>
      <td align="center" width="33%">
        <img src="docs/images/v6_accueil_compositeur.png" alt="Accueil et Compositeur ECHO-UI" width="100%">
        <br><sub><b>Compositeur ECHO-UI &amp; Routage Multi-Moteurs</b></sub>
      </td>
      <td align="center" width="33%">
        <img src="docs/images/v6_side_chat_fusion.png" alt="Side-Chat parallèle et fusion" width="100%">
        <br><sub><b>Side-Chat Parallèle &amp; Fusion</b></sub>
      </td>
      <td align="center" width="33%">
        <img src="docs/images/v6_visuel_interactif.png" alt="Studio Visuel Interactif" width="100%">
        <br><sub><b>Studio Visuel Interactif (gVisor)</b></sub>
      </td>
    </tr>
  </table>
</div>

---

## ⚙️ Prérequis & Déploiement Rapide

### Prérequis

- **OS** : Linux natif (Ubuntu / Debian), Windows 11 avec **WSL2** (Docker natif, sans Docker Desktop) ou Windows 11 avec **Hyper-V**.
- **Matériel** : **8 Go de RAM recommandés** (minimum ~7 Go RAM+Swap pour le build Vite initial d'`echo-webui` ; `install-stack.sh` crée un `/swapfile` de 4 Go sous Linux), **4 vCPU**, **20 Go+ d'espace disque libre recommandés** (10 Go minimum bloquant ; VHDX dynamique de 60 Go sous Hyper-V).
- **Moteur IA** : Configurez le moteur de votre choix après installation — **100 % gratuit et local** via Ollama, ou tout endpoint compatible OpenAI / Gemini.
- **Empreinte** : Déploie **12 conteneurs Docker core** par défaut (dont `gVisor runsc`). La couche périmétrique **BunkerWeb WAF** (8 conteneurs) est optionnelle et s'active séparément via `enable-bunkerweb`.

### Installation

**Linux Natif (Ubuntu / Debian) :**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-linux.sh | sudo bash
```

**WSL2 (Windows) :**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-wsl2.sh | sudo bash
```

**Hyper-V (Windows) :**
*(Provisionne et configure automatiquement une VM Ubuntu 26.04 via Cloud-Init)*
```powershell
.\install-hyperv.ps1
```

---

## 📚 Documentation Technique

- 🌐 **[Documentation Interactive (docs.echo-ai.eu)](https://docs.echo-ai.eu/)** — incluant **[Side-Chat & Compaction](https://docs.echo-ai.eu/08_side_chat_contexte_long.html)**, **[Terminaux, SFTP & Bureau Distant](https://docs.echo-ai.eu/11_terminaux_transferts_bureau.html)** et **[Gouvernance, Observabilité & Évals](https://docs.echo-ai.eu/18_gouvernance_qualite_audit.html)**
- 🗺️ **[Cartographie & Gouvernance des Agents](AGENTS.md)**
- 🔢 **[Politique de Versioning](VERSIONING.md)**
- ⚠️ **[Registre des Risques AI Act (RISK.md)](RISK.md)**
- 📜 **[Licence Apache 2.0](LICENSE)** • **[Attributions & Double Régime (NOTICE)](NOTICE)** • **[Crédits Open Source](CREDITS.md)**

---

*Maintenu par Wilfried BARNAVON — [Releases](https://github.com/Wilfried-Barnavon-Perso/echo-framework/releases) • [Documentation](https://docs.echo-ai.eu)*
