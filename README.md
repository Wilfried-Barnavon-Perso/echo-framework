**🇬🇧 English** | [🇫🇷 Français](README.fr.md)

<div align="center">
  <img src="docs/logo-echo-full.png" alt="ECHO Framework Logo" width="350">
  
  # 🧠 ECHO Framework v6.68.4
  
  **The Sovereign Intelligence Orchestrator**
  
  [![Version](https://img.shields.io/badge/version-6.68.4-8b5cf6.svg)](#)
  [![Open WebUI](https://img.shields.io/badge/Powered%20by-Open%20WebUI-4CAF50.svg)](#)
  [![Gemini](https://img.shields.io/badge/AI-Google%20Gemini-F9AB00.svg)](#)
  [![License](https://img.shields.io/badge/license-Apache%202.0-purple.svg)](#)

  <sub>Dual licensing: ECHO components under **Apache License 2.0** (`LICENSE`) • `16-docker-echo-webui/` interface derived under **Open WebUI License** (default cap of 50 max users) • Attributions: `NOTICE`.</sub>

  *Because a bare LLM is only a mirror. Give it a real backbone.*
</div>

---

## 👋 What is ECHO?

ECHO turns Open WebUI into a **full-featured, hardened agent "à la Google AntiGravity"**.
**ECHO** (Operational Heuristic Cognitive Space) is a sovereign AI orchestration infrastructure engineered to coordinate frontier models (`gemini-codeassist`, `gemini-aistudio`, `ollama-client`, `microsoft-edgetts` & extensible engines) alongside local inference engines. Far beyond an API wrapper, it operates as an enterprise-grade cognitive operating system that equips your LLMs with full agency, infallible memory persistence, and tool-augmented execution across your own infrastructure.

ECHO acts as a **Kernel**: it enforces methodological discipline and execution determinism on the model through an ecosystem of specialized pipes, filters, and isolated containers. AI becomes an autonomous technical collaborator backed by strict structure, seamless contextual continuity, and sandboxed execution.

---

## 🏗️ Global Architecture

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                           PERIMETER SHIELD                                 │
│     BunkerWeb WAF (Anti-Bot Defense) • Dynamic DNS Resolution              │
│     ECHO Auth (SSO & MFA) • Admin Manager • User Manager (my.DOMAIN)       │
└─────────────────────────────────────┬──────────────────────────────────────┘
                                      │
┌─────────────────────────────────────▼──────────────────────────────────────┐
│                         CORTEX (ECHO-UI / WEBUI)                           │
│   • Echo Orchestrator: multi-engine routing (EchoEngineRouter), SQLite v4    │
│   • SSOT Pantheon: 8 logical models (ZEPHYR..HEPHAESTUS) via EngineSpecs   │
│   • Filters & Context: Session Migration/Fork, Smart Context, AEC XML      │
│   • UI & Lifecycle: Unified LLM authentication, automatic migrations       │
│   • Window Manager & HUD: multi-chat windows, quota gauge, Codex UI        │
└──────────────────┬───────────────────────────────────────┬─────────────────┘
                   │                                       │
 ┌─────────────────▼─────────────────┐   ┌─────────────────▼─────────────────┐
 │      MEMORY & VECTORIZATION       │   │        EXECUTION ARSENAL          │
 │ • Local Qdrant (Graduated memory) │   │ • Coding Sandbox (Python / Node)  │
 │ • Harrier-OSS 0.6B (GGUF F16)     │   │ • Native WebGPU (EchoEdgeEmbedding)│
 │ • Multi-workspace Git Codex       │   │ • Browser Worker (Playwright)     │
 │ • Identity Vault (Secrets & MCP)  │   │ • N8N Headless Engine             │
 │ • MCP Broker (Native HTTP proxy)  │   │ • Integrated Audio Bridge (STT/TTS)│
 │                                   │   │ • Delphi Council (Multi-agent)    │
 └───────────────────────────────────┘   └───────────────────────────────────┘
```

---

## ✨ Key Features

- 🔒 **Sovereignty & Perimeter Security**: Your vector stores (Qdrant), 4-database SQLite v4 isolation (`webui.db`, `identity.db`, `session.db`, `engine-<engine>.db`), and workspaces (Codex) stay strictly confined locally across **19 isolated Docker containers** (`11` core + `8` BunkerWeb WAF). Access is guarded by **ECHO Auth** (native IdP with MFA/TOTP, SSO, and adaptive Dual-Tier session management driven by device trust) behind a **BunkerWeb** WAF reverse proxy, overseen by a dedicated **Admin Manager** (real-time monitoring, owner-scoped SSoT pruning, and automated **AEAD `EBKP1` encrypted backups** to NAS / Cloud), and paired with the **User Manager** (`my.DOMAIN`, a self-service portal for footprint tracking, SSO session revocation, self-destructing `.tar.xz` full data export, and MFA-protected autonomous account deletion).
- 🌐 **Native 6-Language Internationalization**: Full UI, toasts, statuses, and server responses natively localized in **FR / EN / ES / DE / IT / PT** (**2,786 keys** per language) from the single-source-of-truth catalog `14-owui-libs/locales/`, with seamless synchronization across the **`auth`**, **`my`** (User Manager), and **`am`** (Admin Manager) portals, **locale-aware** web browsing and search, and multilingual interactive documentation (`docs/`).
- 🧠 **Biomimetic Memory & Native WebGPU**: Put an end to LLM amnesia. Modeled after human memory, ECHO organizes long-term knowledge across **3 dedicated registers** (`alignment_profile`, `learning_hypotheses`, and **`writing_styles` / `Mes Styles`** coupled with `/rédacteur`), ranks memories by importance (up to `Axioms (Level 5)`), and automatically consolidates recurring lessons. Vector indexing leverages the native **EchoEdgeEmbedding** engine powered by WebGPU/WASM hardware acceleration directly inside ECHO-UI (`fp16`/`fp32`, gated by an upfront hardware probe and `GPUDevice` allocation before any download), backed server-side by the local **Harrier-OSS-v1-0.6B** model running on `llama.cpp`.
- 🪢 **Bit-Perfect Semantic Suturing, Windowing & Compaction v2**: The **Echo Orchestrator** preserves surgical session continuity and dynamically drives cognitive escalation across models (`ATHENA`, `PROMETHEUS`, `APOLLO`, `ZEPHYR`) with instant failover (HTTP/2 OAuth2 Circuit Breaker), **Instant Boost Thinking** (`THINKING_POLICY`), and **`API_PRIORITY`** (`serviceTier`) controls. As conversations grow, intermediate turns are deleted, or alternative paths are explored, **smooth long-thread windowing**, **In-Place Automatic Context Compaction v2** (multi-boundary checkpoints), **Transactional Dead-Branch Pruning** (keeping your generated files intact), **Continue in a New Conversation** (two-pass distillation preserving tags), and native **Cloning & Forking** automatically condense or migrate your exchanges, files, multi-space Git Codex, and session vector memory.
- 👥 **Multi-User ECHO Channels (`Écho #0` & Private Partners `Écho #k`)**: Collaborative rooms for up to 8 participants hosted natively on the `Chat` architecture (Silent Suturing in the session database, `@Écho #0` and `@participant` mentions, `4.5s` dynamic typing debounce, `ZEPHYR` Sentinel, and strict MPSI isolation). Every member gets a personal **`Écho #k`** private partner powered by their own quota, whispering private suggestions (`[ ✅ Yes | ❌ No | ✏️ Adjust ]`) prior to room publication.
- 🔐 **Identity Vault & Authenticated Encryption (`AES-256-GCM`)**: Secrets vault encrypted at rest with per-user cryptographic derivation (`HKDF-SHA256`) and anti-substitution contextual binding (`AAD`), enabling third-party services, N8N workflows, and multi-account Model Context Protocol (MCP) servers without ever exposing plaintext credentials to the model or execution logs.
- 🛠️ **Sovereign Toolbox & Dedicated Workers**:
  - **ECHO N8N Orchestrator**: AI-driven design, isolated sandbox testing, and deployment of autonomous automation workflows with on-the-fly secret injection and automatic credential masking.
  - **MCP Broker**: Universal multi-account Model Context Protocol gateway unifying local, resident (Microsoft 365, Google Workspace, France Travail, Sirene), and remote tools with strict per-user isolation.
  - **Integrated Audio Bridge (STT & TTS)**: High-accuracy multimodal speech-to-text transcription and low-latency streaming neural speech synthesis.
  - **Coding Worker Sandbox, Applications, PTY Terminal, SSH & SFTP**: Hermetic multi-language execution (Python 3.14, Node.js 22, and Bash) inside Bubblewrap in synchronous or detached background mode (`manage_sandbox`), real-time interactive web app hosting (`Applications` via HMAC-ticketed proxy), **interactive Xterm.js PTY Terminals** (`Local` `term_*`, `SSH` `ssht_*`, and Windows ConPTY `wint_*`), **sovereign SSH & recursive SFTP file transfers** (`manage_sftp`, unified `SSH | Split | SFTP` explorer) backed by the Identity Vault and `28-docker-client`, plus anti-zombie lifecycle supervision.
  - **Browser Worker**: Asynchronous autonomous web browsing powered by Playwright with Zero-DOM-Trace architecture, off-DOM visual cursor overlay, anti-bot evasion, and precision visual targeting.
  - **ECHO Remote Desktop (Windows 11)**: Sovereign Go desktop agent (`29-desktop-agent`) with embedded `ffmpeg`, real-time H.264/Opus streaming, **6 granular human-controlled modes** (`Local Only`, `Remote Console`, `User View`, `Agent View`, `User Control`, `Agent Control`), **clipboard access lock** (disabled by default), interactive **ConPTY PowerShell (`wint_*`)** console, and 100% RAM stateless fMP4 audiovisual observation (`observe_desktop` / `delegate_desktop_agent`).
  - **Visual Studio, Supervised Imaging, ECHO Codex & Delphi V2**: In-memory self-verified 2D/3D interactive visualizations, creation studio, multi-image blending and iterative supervised image editing (`generate_image` via `MODEL_HEPHAESTUS`), integrated CodeMirror 6 editor spanning **5 spaces** (`main`, `plans`, `generated`, `sandbox`, `files`) with **AI-assisted editing, Diff pre-validation, and streaming `.zip` export**, virtualized hex viewer, live multimedia preview (Markdown, HTML, SVG, PDF, images with mobile pinch-zoom, instant copy and export), read-only cross-conversation lookup, **clickable Codex links** directly inside AI replies, parallelized **Delphi V2** multi-agent roundtables (`consult_council` with tool access, unanimous early consensus, and multi-round continuity), and multi-tier **Phalanxes** (`consult_phalanx` with hierarchical delegation, `handoff` relays, and sandbox isolation) backed by the `Skills` manager.
  - **Window Manager (`EchoWM`), HUD, Subagents & Tool Advisor**: Multi-chat and multi-browser window manager with strict owner isolation, real-time sliced subagent tracking (`Subagents`), **Calendar**, recurring **Automations** (with **4 destination modes** including **`channel` mode**), and **Inbox**, **Context Gauge & Cloud Quotas (5h / Weekly)** with turn-1 differential tracking and compaction counter, plus an **Operational Tool Advisor (`tool_advisor`)** backed by **14 specialized manuals** (including unified cross-conversation access `ui_conversations.md` and `remote_desktop.md`) covering a streamlined arsenal of **82 tools** across **19 modules** (with on-demand Tool Packs loading via `activate_tool_packs`).

---

## 🚀 Quick Deployment

The entire infrastructure deploys in minutes via idempotent scripts orchestrating the Docker stack in dependency stages.

**On Native Linux (Ubuntu / Debian):**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-linux.sh | sudo bash
```

**On WSL2 (Windows):**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-wsl2.sh | sudo bash
```

**On Hyper-V (Windows):**
*(Automatically provisions and configures a dedicated Ubuntu 26.04 Linux VM with Cloud-Init)*
```powershell
.\install-hyperv.ps1
```

---

## 📚 Technical Documentation

Explore system architecture, agent governance, and framework modules in depth:

- 🗺️ **[System Mapping & Agent Governance](AGENTS.md)**
- 🔢 **[Versioning Policy](VERSIONING.md)**
- ⚠️ **[AI Act Risk Register (RISK.md)](RISK.md)**
- 📜 **[Apache 2.0 License](LICENSE)** • **[Attributions & Dual Licensing (NOTICE)](NOTICE)** • **[Open Source Credits](CREDITS.md)**
- 🌐 **[Interactive Technical Documentation](docs/index.html)**

---

*Built with 🧠 & ❤️ by Wilfried BARNAVON. Ready to resonate.*
