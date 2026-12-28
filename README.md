**🇬🇧 English** | [🇫🇷 Français](README.fr.md)

<div align="center">
  <img src="docs/logo-echo-full.png" alt="ECHO Framework Logo" width="350">
  
  # 🧠 ECHO Framework v6.69.13
  
  **The Sovereign Intelligence Orchestrator**
  
  [![Version](https://img.shields.io/badge/version-6.69.13-8b5cf6.svg)](#)
  [![Open WebUI](https://img.shields.io/badge/Powered%20by-Open%20WebUI-4CAF50.svg)](#)
  [![Gemini](https://img.shields.io/badge/AI-Google%20Gemini-F9AB00.svg)](#)
  [![License](https://img.shields.io/badge/license-Apache%202.0-purple.svg)](#)

  <sub>Dual licensing: ECHO components under **Apache License 2.0** (`LICENSE`) • `16-docker-echo-webui/` interface derived under **Open WebUI License** (default cap of 50 max users) • Attributions: `NOTICE`.</sub>

  *Because a bare LLM is only a mirror. Give it a real backbone.*
</div>

---

## 👋 What is ECHO?

ECHO turns Open WebUI into a **full-featured, hardened agent "à la Google AntiGravity"**.
**ECHO** (Operational Heuristic Cognitive Space) is a sovereign AI orchestration infrastructure engineered to coordinate **6 multi-instance AI engines** (`gemini-codeassist`, `gemini-aistudio`, `gemini-vertex` up to 10 instances, `ollama-client` up to 10 instances, `openai-compat` up to 10 instances, and `microsoft-edgetts`) alongside local inference. Far beyond an API wrapper, it operates as an enterprise-grade cognitive operating system that equips your LLMs with full agency, infallible memory persistence, and tool-augmented execution across your own infrastructure.

ECHO acts as a **Kernel**: it enforces methodological discipline and execution determinism on the model through an ecosystem of specialized pipes, filters, and isolated containers. AI becomes an autonomous technical collaborator backed by strict structure, seamless contextual continuity, and sandboxed execution.

---

## 🏗️ Global Architecture

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                           PERIMETER SHIELD                                 │
│     BunkerWeb WAF (TLS 1.3 PQC & Anti-Bot) • Dynamic DNS Resolution        │
│     ECHO Auth (SSO & MFA) • Admin Manager • User Manager (my.DOMAIN)       │
└─────────────────────────────────────┬──────────────────────────────────────┘
                                      │
┌─────────────────────────────────────▼──────────────────────────────────────┐
│                         CORTEX (ECHO-UI / WEBUI)                           │
│   • Echo Orchestrator: 6 multi-instance engines (EchoEngineRouter),        │
│     SQLite v5 (4-DB isolation + side_chat_threads)                         │
│   • SSOT Pantheon: 10 logical constants (ZEPHYR..ATHENA + DIONYSOS,        │
│     HEPHAESTUS, HERMES, PEITHO, DISTILLATION, IMAGE_GEN)                   │
│   • Filters & Context: Side-Chat, EchoCompactionBoundary, AEC XML          │
│   • Governance: OTel Observability, HMAC-SHA256 Audit, 12 Semantic Evals   │
│   • Window Manager & HUD: multi-chat windows, PAYG cost & quotas, Codex UI │
└──────────────────┬───────────────────────────────────────┬─────────────────┘
                   │                                       │
 ┌─────────────────▼─────────────────┐   ┌─────────────────▼─────────────────┐
 │      MEMORY & VECTORIZATION       │   │        EXECUTION ARSENAL          │
 │ • Local Qdrant (Graduated memory) │   │ • Coding Sandbox (gVisor runsc)   │
 │ • Harrier-OSS 0.6B (GGUF F16)     │   │ • Native WebGPU (EchoEdgeEmbedding)│
 │ • Multi-workspace Git Codex       │   │ • Browser Worker (Playwright)     │
 │ • Identity Vault (AES-256-GCM)    │   │ • N8N Headless Engine             │
 │ • MCP Broker (Native HTTP proxy)  │   │ • Integrated Audio Bridge (STT/TTS)│
 │ • Socket Proxy (echo-am-docker)   │   │ • Delphi Council & Phalanxes      │
 └───────────────────────────────────┘   └───────────────────────────────────┘
```

---

## ✨ Key Features

- 🔒 **Sovereignty & Perimeter Security**: Your vector stores (Qdrant), **SQLite v5** 4-database isolation (`webui.db`, `identity.db`, `session.db` including `side_chat_threads`, and per-user/per-session `engine-<engine>.db`), and workspaces (Codex) stay strictly confined locally across **20 isolated Docker containers** (**12** core including the L7 deny-by-default `echo-socket-proxy` on the internal `echo-am-docker` network + **8** BunkerWeb WAF) with strict **fail-closed `gVisor runsc`** kernel sandboxing on `echo-coding-worker`. Access is guarded by **ECHO Auth** (native IdP with MFA/TOTP, SSO, and adaptive Dual-Tier session management driven by device trust) behind a **BunkerWeb** WAF reverse proxy, overseen by a dedicated **Admin Manager** (real-time monitoring, owner-scoped SSoT pruning, and automated **AEAD `EBKP1` encrypted backups** to NAS / Cloud), and paired with the **User Manager** (`my.DOMAIN`, a self-service portal for footprint tracking, SSO session revocation, self-destructing `.tar.xz` full data export, and MFA-protected autonomous account deletion).
- 🌐 **Native 6-Language Internationalization**: Full UI, toasts, statuses, and server responses natively localized in **FR / EN / ES / DE / IT / PT** (**3,109 keys** per language) from the single-source-of-truth catalog `14-owui-libs/locales/`, with seamless synchronization across the **`auth`**, **`my`** (User Manager), and **`am`** (Admin Manager) portals, **locale-aware** web browsing and search, and multilingual interactive documentation (`docs/`).
- 🧠 **Biomimetic Memory & Native WebGPU**: Put an end to LLM amnesia. Modeled after human memory, ECHO organizes long-term knowledge across **3 dedicated registers** (`alignment_profile`, `learning_hypotheses`, and **`writing_styles` / `Mes Styles`** coupled with `/rédacteur`), ranks memories by importance (up to `Axioms (Level 5)`), and automatically consolidates recurring lessons. Vector indexing leverages the native **EchoEdgeEmbedding** engine powered by WebGPU/WASM hardware acceleration directly inside ECHO-UI (`fp16`/`fp32`, gated by an upfront hardware probe and `GPUDevice` allocation before any download), backed server-side by the local **Harrier-OSS-v1-0.6B** model running on `llama.cpp`.
- 🪢 **Bit-Perfect Semantic Suturing, Side-Chat & Compaction Boundaries**: The **Echo Orchestrator** preserves surgical session continuity and dynamically drives cognitive escalation across the **10-constant Pantheon** (`MODEL_ZEPHYR`, `MODEL_APOLLO`, `MODEL_PROMETHEUS`, `MODEL_ATHENA` in the conversational pyramid, plus `MODEL_DIONYSOS`, `MODEL_HEPHAESTUS`, `MODEL_HERMES`, `MODEL_PEITHO`, `MODEL_DISTILLATION`, and `MODEL_IMAGE_GEN`) with instant failover (HTTP/2 OAuth2 Circuit Breaker), **Instant Boost Thinking**, and **`API_PRIORITY`** (`serviceTier`) controls. Spin up parallel **Side-Chat** threads (`EchoSideChatTab`) to explore tangents without polluting your main context, then merge insights back via **`Mode verbatim`** or **`Résumer avant fusion`**. Navigate long sessions with **interactive compaction boundaries** (`EchoCompactionBoundary`), **Transactional Dead-Branch Pruning**, **Continue in a New Conversation**, and native **Cloning & Forking**.
- 📊 **Observability, HMAC Audit, Semantic Evals & PAYG Cost Tracking**: Monitor multi-currency PAYG token costs (`echo_pricing.py` / `usage_ledger` backed by `models.dev` & ECB FX rates), export opt-in OpenTelemetry spans, verify tamper-evident **HMAC-SHA256** chained audit ledgers (`audit_events` / `audit_seals`), run **12 frozen semantic evaluations** (`MPSI` / `PRAF` / `PARE` / `PCD`) directly from the Admin UI, or connect external **Promptfoo** / **`inspect_ai`** harnesses over the ephemeral **SSH Eval Bridge** (`127.0.0.1:8035-8039`).
- 👥 **Multi-User ECHO Channels (`Écho #0` & Private Partners `Écho #k`)**: Collaborative rooms for up to 8 participants hosted natively on the `Chat` architecture (Silent Suturing in the session database, `@Écho #0` and `@participant` mentions, `4.5s` dynamic typing debounce, `ZEPHYR` Sentinel, and strict MPSI isolation). Every member gets a personal **`Écho #k`** private partner powered by their own quota, whispering private suggestions (`[ ✅ Yes | ❌ No | ✏️ Adjust ]`) prior to room publication.
- 🔐 **Identity Vault & Authenticated Encryption (`AES-256-GCM`)**: Secrets vault encrypted at rest with per-user cryptographic derivation (`HKDF-SHA256`) and anti-substitution contextual binding (`AAD`), enabling third-party services, N8N workflows, and multi-account Model Context Protocol (MCP) servers without ever exposing plaintext credentials to the model or execution logs.
- 🛠️ **Sovereign Toolbox & Dedicated Workers**:
  - **ECHO N8N Orchestrator**: AI-driven design, isolated sandbox testing, and deployment of autonomous automation workflows with on-the-fly secret injection and automatic credential masking.
  - **MCP Broker**: Universal multi-account Model Context Protocol gateway unifying local, resident (Microsoft 365, Google Workspace, France Travail, Sirene), and remote tools with strict per-user isolation.
  - **Integrated Audio Bridge (STT & TTS)**: High-accuracy multimodal speech-to-text transcription and low-latency streaming neural speech synthesis.
  - **Coding Worker Sandbox (`gVisor runsc`), Applications, PTY Terminal, SSH & SFTP**: Hermetic multi-language execution (Python 3.14, Node.js 22 / **TypeScript**, **Go 1.27**, and Bash) inside **strict fail-closed `gVisor runsc`** + Bubblewrap in synchronous or detached background mode (`manage_sandbox`), real-time interactive web app hosting (`Applications` via HMAC-ticketed proxy), **interactive Xterm.js PTY Terminals** (`Local` `term_*`, `SSH` `ssht_*`, and Windows ConPTY `wint_*`), **sovereign SSH & continuous 256 KiB chunked recursive SFTP file transfers** (`manage_sftp`, `SFTP_CHUNK_BYTES`, unified `SSH | Split | SFTP` explorer) backed by the Identity Vault and `28-docker-client`, plus anti-zombie lifecycle supervision.
  - **Browser Worker**: Asynchronous autonomous web browsing powered by Playwright with Zero-DOM-Trace architecture, off-DOM visual cursor overlay, anti-bot evasion, and precision visual targeting.
  - **ECHO Remote Desktop (Windows 11)**: Sovereign Go desktop agent (`29-desktop-agent`) with embedded `ffmpeg`, real-time H.264/Opus streaming, **6 granular human-controlled modes** (`Local Only`, `Remote Console`, `User View`, `Agent View`, `User Control`, `Agent Control`), **clipboard access lock** (disabled by default), interactive **ConPTY PowerShell (`wint_*`)** console, and 100% RAM stateless fMP4 audiovisual observation (`observe_desktop` / `delegate_desktop_agent`).
  - **Visual Studio, Supervised Imaging, ECHO Codex & Delphi V2**: In-memory self-verified 2D/3D interactive visualizations, creation studio, multi-image blending and iterative supervised image editing (`generate_image` via `MODEL_HEPHAESTUS`), integrated CodeMirror 6 editor spanning **5 spaces** (`main`, `plans`, `generated`, `sandbox`, `files`) with **file-tree explorer (`show_file_explorer`), AI-assisted editing, Diff pre-validation, differentiated transfer limits (256 MiB on `main` vs 3 GiB on `sandbox`), and streaming `.zip` export**, virtualized hex viewer, live multimedia preview (Markdown, HTML, SVG, PDF, images with mobile pinch-zoom, instant copy and export), read-only cross-conversation lookup, **clickable Codex links** directly inside AI replies, parallelized **Delphi V2** multi-agent roundtables (`consult_council`), and multi-tier **Phalanxes** (`consult_phalanx`) backed by the `Skills` manager.
  - **Window Manager (`EchoWM`), HUD, `EchoEvents`, Subagents & Tool Advisor**: Multi-chat and multi-browser window manager with strict owner isolation, streamlined **3-level `EchoEvents` live activity tracking** (`major` / `running` / `error`), real-time sliced subagent tracking (`Subagents`), **Calendar**, recurring **Automations** (with **4 destination modes** including **`channel` mode**), and **Inbox**, **Context Gauge, PAYG Cost & Cloud Quotas (5h / Weekly)** with turn-1 differential tracking and compaction counter, plus an **Operational Tool Advisor (`tool_advisor`)** backed by **14 specialized manuals** covering a streamlined arsenal of **82 `@echo_tool` tools** across **19 modules** (with on-demand Tool Packs loading via `activate_tool_packs`).

---

## 🖼️ Visual Showcase

<div align="center">
  <table>
    <tr>
      <td align="center" width="33%">
        <img src="docs/images/v6_accueil_compositeur.png" alt="ECHO-UI Home & Composer" width="100%">
        <br><sub><b>ECHO-UI Composer &amp; Pantheon Routing</b></sub>
      </td>
      <td align="center" width="33%">
        <img src="docs/images/v6_side_chat_fusion.png" alt="Side-Chat Parallel Thread & Merge" width="100%">
        <br><sub><b>Side-Chat Parallel Thread &amp; Merge</b></sub>
      </td>
      <td align="center" width="33%">
        <img src="docs/images/v6_visuel_interactif.png" alt="Interactive Visual Studio" width="100%">
        <br><sub><b>Interactive Visual Studio (gVisor)</b></sub>
      </td>
    </tr>
  </table>
</div>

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
- 🌐 **[Interactive Technical Documentation](docs/index.html)** — including **[Side-Chat & Compaction](docs/08_side_chat_contexte_long.html)**, **[Terminals, SFTP & Remote Desktop](docs/11_terminaux_transferts_bureau.html)**, and **[Governance, Observability & Evals](docs/18_gouvernance_qualite_audit.html)**

---

*Built with 🧠 & ❤️ by Wilfried BARNAVON. Ready to resonate.*
