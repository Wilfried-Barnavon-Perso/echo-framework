[🇬🇧 English](README.md) | **🇫🇷 Français**

<div align="center">
  <img src="docs/logo-echo-full.png" alt="ECHO Framework Logo" width="350">
  
  # 🧠 ECHO Framework v6.69.13
  
  **The Sovereign Intelligence Orchestrator**
  
  [![Version](https://img.shields.io/badge/version-6.69.13-8b5cf6.svg)](#)
  [![Open WebUI](https://img.shields.io/badge/Powered%20by-Open%20WebUI-4CAF50.svg)](#)
  [![Gemini](https://img.shields.io/badge/AI-Google%20Gemini-F9AB00.svg)](#)
  [![License](https://img.shields.io/badge/license-Apache%202.0-purple.svg)](#)

  <sub>Double régime : composants ECHO sous **Apache License 2.0** (`LICENSE`) • interface `16-docker-echo-webui/` dérivée sous **Open WebUI License** (plafond par défaut de 50 utilisateurs max) • Attributions : `NOTICE`.</sub>

  *Parce qu'un LLM nu n'est qu'un miroir. Donnez-lui une véritable colonne vertébrale.*
</div>

---

## 👋 Qu'est-ce qu'ECHO ?

ECHO transforme Open WebUI en un **véritable agent sécurisé "à la Google AntiGravity"**. 
**ECHO** (Espace Cognitif Heuristique Opérationnel) est une infrastructure d'intelligence artificielle souveraine, conçue pour orchestrer **6 moteurs IA multi-instances** (`gemini-codeassist`, `gemini-aistudio`, `gemini-vertex` jusqu'à 10 instances, `ollama-client` jusqu'à 10 instances, `openai-compat` jusqu'à 10 instances, et `microsoft-edgetts`) aux côtés de l'inférence locale. Ce n'est pas un simple wrapper d'API, mais un véritable système d'exploitation cognitif de niveau entreprise qui dote vos LLMs d'une autonomie totale, d'une persistance mémoire infaillible et d'une force d'action outillée sur votre infrastructure.

ECHO agit comme un **Kernel** : il impose ses règles méthodologiques et son déterminisme au modèle via un écosystème de pipes, de filtres et de conteneurs spécialisés. L'IA devient un collaborateur technique autonome doté d'une structure rigoureuse, d'une persistance contextuelle sans faille et d'une exécution isolée.

---

## 🏗️ Architecture Globale

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                        BOUCLIER PÉRIMÉTRIQUE                            │
│    WAF BunkerWeb (TLS 1.3 PQC & Anti-Bot) • Résolution DNS Dynamique    │
│    ECHO Auth (SSO & MFA) • Admin Manager • User Manager (my.DOMAINE)    │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │
┌────────────────────────────────────▼────────────────────────────────────┐
│                        CORTEX (ECHO-UI / WEBUI)                         │
│   • Echo Orchestrator : 6 moteurs multi-instances (EchoEngineRouter),   │
│     SQLite v5 (isolation 4 bases + side_chat_threads)                   │
│   • Panthéon SSOT : 10 constantes logiques (ZEPHYR..ATHENA + DIONYSOS,  │
│     HEPHAESTUS, HERMES, PEITHO, DISTILLATION, IMAGE_GEN)                │
│   • Filtres & Contexte : Side-Chat, EchoCompactionBoundary, AEC XML     │
│   • Gouvernance : Observabilité OTel, Audit HMAC-SHA256, 12 Évals       │
│   • Window Manager & HUD : multi-chats, coûts PAYG & quotas, Codex UI   │
└──────────────────┬───────────────────────────────────┬──────────────────┘
                   │                                   │
 ┌─────────────────▼─────────────────┐   ┌─────────────▼─────────────────┐
 │       MÉMOIRE & VECTORISATION     │   │      ARSENAL D'EXÉCUTION      │
 │ • Qdrant local (Mémoire graduée)  │   │ • Coding Sandbox (gVisor runsc)│
 │ • Harrier-OSS 0.6B (GGUF F16)     │   │ • WebGPU Natif (EchoEdgeEmbedding) │
 │ • Codex Git multi-workspaces      │   │ • Browser Worker (Playwright) │
 │ • Identity Vault (AES-256-GCM)    │   │ • N8N Headless Engine         │
 │ • MCP Broker (Proxy HTTP natif)   │   │ • Pont Audio (STT & TTS)      │
 │ • Socket Proxy (echo-am-docker)   │   │ • Conseil Delphi & Phalanges  │
 └───────────────────────────────────┘   └───────────────────────────────┘
```

---

## ✨ Fonctionnalités Clés

- 🔒 **Souveraineté & Sécurité Périmétrique** : Vos bases vectorielles (Qdrant), la séparation **SQLite v5** sur 4 bases (`webui.db`, `identity.db`, `session.db` incluant `side_chat_threads`, et `engine-<moteur>.db` utilisateur & session) et vos fichiers (Codex) restent confinés localement sur **20 conteneurs Docker isolés** (**12** applicatifs incluant le sidecar L7 Deny-by-Default `echo-socket-proxy` sur réseau interne `echo-am-docker` + **8** BunkerWeb WAF), avec confinement noyau strict **`gVisor runsc` (fail-closed)** sur `echo-coding-worker`. L'accès est protégé par **ECHO Auth** (IdP natif avec MFA/TOTP, SSO et gestion de sessions Dual-Tier adaptative selon le niveau de confiance de l'appareil) placé derrière un reverse-proxy WAF **BunkerWeb**, supervisé par un **Admin Manager** dédié (monitoring temps réel, élagage SSoT par propriétaire et **sauvegardes chiffrées AEAD `EBKP1`** automatisées sur NAS / Cloud), et complété par le **User Manager** (`my.DOMAINE`, portail self-service de suivi d'empreinte, révocation des sessions SSO, export intégral `.tar.xz` auto-détruit après téléchargement et suppression autonome du compte sous contrôle MFA).
- 🌐 **Internationalisation Native (6 Langues)** : Interface complète, toasts, statuts et réponses serveur localisés nativement en **FR / EN / ES / DE / IT / PT** (**3 109 clés** par langue) depuis le catalogue SSOT `14-owui-libs/locales/`, avec synchronisation directe dans les portails **`auth`**, **`my`** (User Manager) et **`am`** (Admin Manager), navigation et recherche web **locale-aware** ainsi qu'une documentation technique multilingue (`docs/`).
- 🧠 **Mémoire Biomimétique & WebGPU Natif** : Fini l'amnésie des LLMs. Calquée sur la mémoire humaine, l'architecture structure la connaissance à long terme en **3 registres dédiés** (`alignment_profile`, `learning_hypotheses` et **`writing_styles` / `Mes Styles`** couplé à `/rédacteur`), hiérarchise les souvenirs selon leur importance (jusqu'aux `Axiomes (Niveau 5)`) et consolide automatiquement les apprentissages récurrents. L'indexation vectorielle s'appuie sur le module natif **EchoEdgeEmbedding** exploitant l'accélération matérielle WebGPU/WASM directement au cœur d'ECHO-UI (`fp16`/`fp32`, validée en amont par une sonde matérielle et l'allocation du `GPUDevice` avant tout téléchargement), relayé côté serveur par le modèle local **Harrier-OSS-v1-0.6B** sous `llama.cpp`.
- 🪢 **Suture Sémantique (Bit-perfect), Side-Chat & Bornes de Compaction** : L'**Echo Orchestrator** garantit une continuité de session chirurgicale et pilote dynamiquement l'escalade cognitive sur le **Panthéon à 10 constantes logiques** (`MODEL_ZEPHYR`, `MODEL_APOLLO`, `MODEL_PROMETHEUS`, `MODEL_ATHENA` en pyramide conversationnelle, complétés par `MODEL_DIONYSOS`, `MODEL_HEPHAESTUS`, `MODEL_HERMES`, `MODEL_PEITHO`, `MODEL_DISTILLATION` et `MODEL_IMAGE_GEN`) avec bascule instantanée (Circuit Breaker OAuth2 en HTTP/2), **Instant Boost Thinking** et pilotage **`API_PRIORITY`** (`serviceTier`). Lancez des fils parallèles **Side-Chat** (`EchoSideChatTab`) pour explorer une piste sans polluer votre contexte principal, puis réinjectez le résultat via **`Mode verbatim`** ou **`Résumer avant fusion`**. Naviguez dans les longues discussions grâce aux **bornes interactives de compaction** (`EchoCompactionBoundary`), à l'**Élagage Transactionnel des Branches Mortes**, à l'action **Poursuivre dans une nouvelle conversation** et au **Clonage / Bifurcation (Fork)** natif.
- 📊 **Observabilité Cortex, Audit HMAC-SHA256, Évaluations & Coûts PAYG** : Suivez les coûts PAYG multi-devises (`echo_pricing.py` / `usage_ledger` adossé à `models.dev` et aux taux BCE), exportez des traces OpenTelemetry opt-in, vérifiez les journaux d'audit chaînés **HMAC-SHA256** (`audit_events` / `audit_seals`), exécutez **12 évaluations sémantiques figées** (`MPSI` / `PRAF` / `PARE` / `PCD`) depuis la console Admin ou raccordez des bancs externes **Promptfoo** / **`inspect_ai`** via le **Bridge d'évaluation externe SSH** (`127.0.0.1:8035-8039`).
- 👥 **Canaux ECHO Multi-Utilisateurs (`Écho #0` & Partenaires Privées `Écho #k`)** : Salons collaboratifs jusqu'à 8 participants hébergés nativement sur l'architecture `Chat` (Suture Silencieuse en base de session, mentions `@Écho #0` et `@participant`, debounce clavier dynamique `4.5s`, Sentinelle `ZEPHYR` et isolation MPSI stricte). Chaque membre dispose de sa propre partenaire privée **`Écho #k`** alimentée par son quota personnel, qui chuchote ses suggestions en privé (`[ ✅ Oui | ❌ Non | ✏️ Ajuster ]`) avant toute publication dans le salon.
- 🔐 **Identity Vault & Chiffrement Authentifié (`AES-256-GCM`)** : Coffre-fort de secrets chiffré au repos avec dérivation cryptographique par utilisateur (`HKDF-SHA256`) et liaison contextuelle anti-substitution (`AAD`), permettant de connecter des services tiers, des workflows N8N ou des serveurs Model Context Protocol (MCP) multi-comptes sans jamais exposer vos clés en clair au modèle ni dans les journaux d'exécution.
- 🛠️ **Sovereign Toolbox & Workers Dédiés** :
  - **ECHO N8N Orchestrator** : Conception, test en Sandbox isolée et déploiement de workflows d'automatisation autonomes directement pilotés par l'IA, avec injection à la volée et masquage automatique des secrets.
  - **MCP Broker** : Passerelle universelle Model Context Protocol multi-comptes unifiant l'accès aux outils locaux, résidents (Microsoft 365, Google Workspace, France Travail, Sirene) et distants avec isolation stricte par utilisateur.
  - **Pont Audio Intégré (STT & TTS)** : Transcription vocale multimodale haute précision et synthèse vocale neuronale fluide en streaming.
  - **Coding Worker Sandbox (`gVisor runsc`), Applications, Terminal PTY, SSH & SFTP** : Exécution hermétique de code multi-langages (Python 3.14, Node.js 22 / **TypeScript**, **Go 1.27** et Bash) sous **`gVisor runsc` strict (fail-closed)** + Bubblewrap en mode synchrone ou détaché en arrière-plan (`manage_sandbox`), déploiement d'applications web interactives temps réel (`Applications` via proxy ticketé HMAC), **Terminaux PTY interactifs Xterm.js** (`Local` `term_*`, `SSH` `ssht_*` et ConPTY Windows `wint_*`), **connecteur SSH souverain et transferts SFTP récursifs continus par blocs de 256 Kio** (`manage_sftp`, `SFTP_CHUNK_BYTES`, explorateur unifié `SSH | Split | SFTP`) adossés à l'Identity Vault et à `28-docker-client`, avec supervision de cycle de vie anti-zombie.
  - **Browser Worker** : Navigation web autonome asynchrone propulsée par Playwright avec architecture Zéro-Trace DOM, curseur incrusté hors-DOM, contournement anti-bot et ciblage visuel de précision.
  - **ECHO Remote Desktop (Windows 11)** : Agent Go souverain (`29-desktop-agent`) avec `ffmpeg` embarqué, streaming temps réel H.264/Opus, **6 modes granulaires contrôlés par l'humain** (`Local Only`, `Remote Console`, `User View`, `Agent View`, `User Control`, `Agent Control`), **verrouillage du presse-papiers** (désactivé par défaut), console interactive **ConPTY PowerShell (`wint_*`)** et observation audiovisuelle fMP4 sans état 100 % RAM (`observe_desktop` / `delegate_desktop_agent`).
  - **Studio Visuel, Imagerie Supervisée, ECHO Codex & Delphi V2** : Génération de visualisations interactives 2D/3D auto-vérifiées en mémoire vive, studio de création, fusion multi-images et retouche itérative d'images supervisées (`generate_image` via `MODEL_HEPHAESTUS`), éditeur de code intégré (CodeMirror 6) sur **5 espaces** (`main`, `plans`, `generated`, `sandbox`, `files`) avec **explorateur d'arborescence (`show_file_explorer`), édition assistée par IA, pré-validation Diff, plafonds de transfert différenciés (256 Mio sur `main` vs 3 Gio sur `sandbox`) et export `.zip` en streaming**, visionneuse hexadécimale virtualisée, prévisualisation multimédia en direct (Markdown, HTML, SVG, PDF, images avec zoom tactile mobile, copie et export instantanés), consultation inter-conversations en lecture seule, **liens Codex cliquables** directement dans les réponses de l'IA, tables rondes multi-agents parallélisées **Delphi V2** (`consult_council`) et **Phalanges multi-niveaux** (`consult_phalanx`) adossées au gestionnaire de compétences (`Skills`).
  - **Window Manager (`EchoWM`), HUD, `EchoEvents`, Sous-agents & Conseiller d'Outils** : Gestionnaire de fenêtres multi-chats et multi-navigateurs avec isolation stricte par propriétaire, suivi d'activité épuré à **3 niveaux `EchoEvents`** (`major` / `running` / `error`), suivi temps réel en tranches des sous-agents (`Sous-agents`), **Calendrier**, **Automatisations** récurrentes (**4 modes de destination** dont le mode **`channel` / `Canal ECHO`**) et **Boîte de réception**, **Jauge Contextuelle, Coûts PAYG & Quotas Cloud (5h / Semaine)** avec suivi différentiel dès le premier tour et compteur de compaction, et **Expert-Conseil Opérationnel (`tool_advisor`)** adossé à **14 manuels spécialisés** couvrant **82 outils `@echo_tool`** répartis dans **19 modules** (avec chargement à la demande par Tool Packs via `activate_tool_packs`).

---

## 🖼️ Aperçu Visuel

<div align="center">
  <table>
    <tr>
      <td align="center" width="33%">
        <img src="docs/images/v6_accueil_compositeur.png" alt="Accueil et Compositeur ECHO-UI" width="100%">
        <br><sub><b>Compositeur ECHO-UI &amp; Routage Panthéon</b></sub>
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

## 🚀 Déploiement Rapide

L'infrastructure s'installe en quelques minutes via des scripts idempotents orchestrant la stack Docker complète par paliers de dépendances.

**Sur Linux Natif (Ubuntu / Debian) :**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-linux.sh | sudo bash
```

**Sur WSL2 (Windows) :**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-wsl2.sh | sudo bash
```

**Sur Hyper-V (Windows) :**
*(Provisionne et configure automatiquement une VM Linux dédiée sous Ubuntu 26.04 avec Cloud-Init)*
```powershell
.\install-hyperv.ps1
```

---

## 📚 Documentation Technique

Pour explorer en profondeur la cartographie du système, la gouvernance des agents ou les modules du framework :

- 🗺️ **[Cartographie & Gouvernance des Agents](AGENTS.md)**
- 🔢 **[Politique de Versioning](VERSIONING.md)**
- ⚠️ **[Registre des Risques AI Act (RISK.md)](RISK.md)**
- 📜 **[Licence Apache 2.0](LICENSE)** • **[Attributions & Double Régime (NOTICE)](NOTICE)** • **[Crédits Open Source](CREDITS.md)**
- 🌐 **[Documentation Technique Interactive](docs/index.html)** — incluant **[Side-Chat & Compaction](docs/08_side_chat_contexte_long.html)**, **[Terminaux, SFTP & Bureau Distant](docs/11_terminaux_transferts_bureau.html)** et **[Gouvernance, Observabilité & Évals](docs/18_gouvernance_qualite_audit.html)**

---

*Built with 🧠 & ❤️ by Wilfried BARNAVON. Ready to resonate.*
