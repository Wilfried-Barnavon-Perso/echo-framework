**🇬🇧 English** | [🇫🇷 Français](README.fr.md)

<div align="center">
  <img src="docs/logo-echo-full.png" alt="ECHO Framework Logo" width="350">

  # 🧠 ECHO Framework v6.69.13

  **Self-Hosted, Multi-Engine Agentic AI Workspace on Top of Open WebUI**

  [![Version](https://img.shields.io/badge/version-6.69.13-8b5cf6.svg)](https://github.com/Wilfried-Barnavon-Perso/echo-framework/releases/latest)
  [![Open WebUI](https://img.shields.io/badge/Powered%20by-Open%20WebUI-4CAF50.svg)](#)
  [![Engines](https://img.shields.io/badge/Engines-Ollama%20%7C%20OpenAI--Compat%20%7C%20Gemini-0ea5e9.svg)](#supported-engines)
  [![Docs](https://img.shields.io/badge/Docs-docs.echo--ai.eu-6366f1.svg)](https://docs.echo-ai.eu)
  [![License](https://img.shields.io/badge/license-Apache%202.0-purple.svg)](LICENSE)

  <sub>Dual licensing: ECHO components under **Apache License 2.0** (`LICENSE`) • `16-docker-echo-webui/` interface derived under **Open WebUI License** (default cap of 50 max users) • Attributions: `NOTICE`.</sub>

  *Bring your own local or cloud models — add sandboxed execution, MCP tooling, persistent memory, and multi-agent orchestration.*
</div>

---

## 👋 What is ECHO?

**ECHO** (Operational Heuristic Cognitive Space) turns Open WebUI into a **self-hosted, hardened agentic workspace**.

It is **engine-agnostic**: run fully locally on **Ollama**, connect **any OpenAI-compatible API**, or plug in **Google Gemini** (AI Studio, Vertex AI, Code Assist) — and mix them across tiers through a single orchestrator (`EchoEngineRouter`). No vendor lock-in and no paid subscription are required.

ECHO acts as an orchestration **Kernel** built from specialized pipes, filters, and isolated Docker workers: it pairs your LLMs with structured tool execution, persistent multi-database SQLite state, long-context compaction, and kernel-sandboxed code execution (`gVisor runsc`).

---

## 🔌 Supported Engines

ECHO supports **6 multi-instance engines** configured from the UI and routed dynamically across logical tiers:

| Engine | Scope | Multi-instance | Auth / Cost |
|---|---|---|---|
| **`ollama-client`** | Local LLMs, optional STT / TTS / image generation | Up to 10 instances | Free / 100% local |
| **`openai-compat`** | Any `/chat/completions` endpoint (vLLM, LiteLLM, OpenRouter, OpenAI, etc.) with PAYG cost tracking & `models.dev` context detection | Up to 10 instances | Local or API key |
| **`gemini-aistudio`** | Google Gemini API (AI Studio) | Single | API key (free tier or PAYG) |
| **`gemini-vertex`** | Google Cloud Vertex AI | Up to 10 instances | GCP OAuth / PKCE |
| **`gemini-codeassist`** | Google Gemini Code Assist | Single | Google OAuth |
| **`microsoft-edgetts`** | Streaming neural text-to-speech | Single | Free / no API key |

---

## 🏗️ Global Architecture

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                    PERIMETER SHIELD (OPTIONAL EDGE LAYER)                  │
│   BunkerWeb WAF (optional — TLS 1.3 PQC) • Dynamic DNS                     │
│   ECHO Auth (SSO & MFA) • Admin Manager • User Manager (my.DOMAIN)         │
└─────────────────────────────────────┬──────────────────────────────────────┘
                                      │
┌─────────────────────────────────────▼──────────────────────────────────────┐
│                         CORTEX (ECHO-UI / WEBUI)                           │
│   • Echo Orchestrator: 6 multi-instance engines (EchoEngineRouter),        │
│     SQLite v5 (4-DB isolation + Side-Chat threads)                         │
│   • Tiered Routing: 10 logical model roles (dynamic cognitive escalation)  │
│   • Context Engine: Side-Chat, Compaction Boundaries, XML Artifacts (AEC)  │
│   • Governance: OTel traces, HMAC-SHA256 audit log, 12 semantic evals      │
│   • Window Manager & HUD: multi-chat windows, PAYG cost & quotas, Codex UI │
└──────────────────┬───────────────────────────────────────┬─────────────────┘
                   │                                       │
 ┌─────────────────▼─────────────────┐   ┌─────────────────▼─────────────────┐
 │      MEMORY & DATA ISOLATION      │   │        EXECUTION WORKERS          │
 │ • Local Qdrant (Graduated memory) │   │ • Coding Sandbox (gVisor runsc)   │
 │ • Harrier-OSS 0.6B (GGUF F16)     │   │ • In-Browser WebGPU Embeddings    │
 │ • Multi-workspace Git Codex       │   │ • Browser Worker (Playwright)     │
 │ • Identity Vault (AES-256-GCM)    │   │ • N8N Workflow Engine             │
 │ • MCP Broker (Native HTTP proxy)  │   │ • Audio Bridge (STT & TTS)        │
 │ • Socket Proxy (echo-am-docker)   │   │ • Delphi Councils & Phalanxes     │
 └───────────────────────────────────┘   └───────────────────────────────────┘
```

---

## ✨ Key Features

- 🔒 **Isolation & Perimeter Security**: Local vector stores (Qdrant), **SQLite v5** 4-database separation (`webui.db`, `identity.db`, `session.db`, and per-user/per-session `engine-<engine>.db`), and Git workspaces stay on your host across **12 core Docker containers** — including a deny-by-default L7 `echo-socket-proxy` (no direct `docker.sock` mount on admin services) and **fail-closed `gVisor runsc`** kernel sandboxing on the coding worker. Includes a native IdP (**ECHO Auth** with SSO & MFA/TOTP), an **Admin Manager** with automated **AEAD-encrypted backups**, a self-service **User Manager** (`my.DOMAIN`, data export & MFA account deletion), and an optional 8-container **BunkerWeb WAF** (TLS 1.3 hybrid post-quantum) for public exposure.
- 🔐 **Identity Vault (`AES-256-GCM` + `HKDF-SHA256`)**: Encrypted secrets vault with per-user key derivation and contextual `AAD` binding. Injects credentials on the fly into MCP servers, SSH/SFTP sessions, and n8n workflows without exposing plaintext secrets to the LLM or execution logs.
- 🪢 **Orchestration, Long Context & Side-Chat**: Dynamic tier routing across 10 logical model roles with automatic failover and thinking-effort controls. Explore tangents in parallel **Side-Chat** threads and merge back verbatim or summarized. Navigate long sessions via interactive **compaction boundaries**, transactional dead-branch pruning, cloning, and forking.
- 💻 **Sandboxed Execution (`gVisor runsc`), Web Apps, Terminals & SFTP**: Run Python 3.14, Node.js 22 / TypeScript, Go 1.27, and Bash inside **fail-closed `gVisor runsc` + Bubblewrap** (synchronous or detached background tasks). Host interactive web apps behind an HMAC-ticketed proxy, open **Xterm.js PTY terminals** (local, SSH, Windows ConPTY), and run chunked recursive **SSH/SFTP** transfers.
- 🛠️ **MCP Broker, Playwright Browser, n8n & Remote Desktop**:
  - **MCP Broker**: Multi-account Model Context Protocol gateway unifying local, resident (Microsoft 365, Google Workspace, France Travail, Sirene), and remote MCP servers with per-user isolation.
  - **Browser Worker**: Asynchronous Playwright automation with off-DOM visual cursor overlay and visual targeting.
  - **n8n Orchestrator**: AI-assisted design, sandbox testing, and deployment of n8n workflows with credential masking.
  - **Windows 11 Remote Desktop Agent**: Go desktop agent with H.264/Opus streaming, 6 human-controlled permission modes (view-only to agent control, clipboard locked by default), and PowerShell ConPTY console.
- 🧠 **Graduated Long-Term Memory & Local Embeddings**: Organizes user preferences, operational lessons, and writing styles across 3 structured registers ranked by importance (levels 1–5) with automatic consolidation. Supports in-browser **WebGPU/WASM** embeddings backed server-side by **Harrier-OSS-v1-0.6B** on `llama.cpp` and local Qdrant.
- 🏛️ **Multi-Agent Councils, Codex Editor & Window Manager**: Run parallel **Delphi V2** multi-agent roundtables and multi-tier **Phalanxes**. Edit files in an integrated **CodeMirror 6 Codex** across 5 workspaces (`main`, `plans`, `generated`, `sandbox`, `files`) with diff pre-validation, hex viewer, multimedia preview, and streaming `.zip` export. Work across multiple chats and browser windows with **EchoWM**, live activity tracking, **Calendar / Automations / Inbox**, and a **context, PAYG cost & quota HUD** backed by 82 tools loaded on demand via Tool Packs.
- 👥 **Multi-User ECHO Channels**: Collaborative rooms for up to 8 participants with `@Écho #0` shared orchestration and personal private assistant threads (`Écho #k`) powered by each member's own engine quota.
- 📊 **Observability, Audit & Evals**: Multi-currency PAYG cost tracking (`models.dev` + ECB FX rates), opt-in OpenTelemetry export, tamper-evident **HMAC-SHA256** chained audit logs, **12 built-in semantic evaluations** in the Admin UI, and an ephemeral SSH bridge for external **Promptfoo** / **`inspect_ai`** runs.
- 🌐 **6-Language i18n**: UI, portals (`auth`, `my`, `am`), statuses, and server responses localized in **FR / EN / ES / DE / IT / PT** from a single catalog (`14-owui-libs/locales/`).

---

## 🖼️ Visual Showcase

<div align="center">
  <a href="_assets/videos/echo_demo_square_1080x1080.mp4">
    <img src="_assets/videos/echo_demo_teaser_15s_square.gif" alt="ECHO Framework — 67s Demo (click to watch with audio)" width="460">
  </a>
  <br>
  <sub><b>▶ <a href="_assets/videos/echo_demo_square_1080x1080.mp4">Watch full EN demo with audio (67s, 8.3 MB)</a></b> • <a href="_assets/videos/echo_demo_square_1080x1080_fr.mp4">Version FR (75s, 9.2 MB)</a></sub>
</div>

<br>

<div align="center">
  <table>
    <tr>
      <td align="center" width="33%">
        <img src="docs/images/v6_accueil_compositeur.png" alt="ECHO-UI Home & Composer" width="100%">
        <br><sub><b>ECHO-UI Composer &amp; Multi-Engine Routing</b></sub>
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

## ⚙️ Requirements & Quick Deployment

### Requirements

- **OS**: Native Linux (Ubuntu / Debian), Windows 11 with **WSL2** (native Docker, no Docker Desktop required), or Windows 11 with **Hyper-V**.
- **Hardware**: **8 GB RAM recommended** (minimum ~7 GB RAM+Swap for the initial `echo-webui` Vite build; `install-stack.sh` creates a 4 GB `/swapfile` on Linux), **4 vCPU**, **20 GB+ free disk recommended** (10 GB hard minimum; 60 GB dynamic VHDX on Hyper-V).
- **AI backend**: Configure any supported engine after install — **100% free & local** with Ollama, or any OpenAI-compatible / Gemini endpoint.
- **Stack footprint**: Installs **12 core Docker containers** by default (including `gVisor runsc`). The 8-container **BunkerWeb WAF** edge layer is optional and enabled separately with `enable-bunkerweb`.

### Install

**Native Linux (Ubuntu / Debian):**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-linux.sh | sudo bash
```

**WSL2 (Windows):**
```bash
curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-wsl2.sh | sudo bash
```

**Hyper-V (Windows):**
*(Provisions and configures a dedicated Ubuntu 26.04 VM via Cloud-Init)*
```powershell
.\install-hyperv.ps1
```

---

## 📚 Technical Documentation

- 🌐 **[Interactive Documentation (docs.echo-ai.eu)](https://docs.echo-ai.eu/)** — including **[Side-Chat & Compaction](https://docs.echo-ai.eu/08_side_chat_contexte_long.html)**, **[Terminals, SFTP & Remote Desktop](https://docs.echo-ai.eu/11_terminaux_transferts_bureau.html)**, and **[Governance, Observability & Evals](https://docs.echo-ai.eu/18_gouvernance_qualite_audit.html)**
- 🗺️ **[System Mapping & Agent Governance](AGENTS.md)**
- 🔢 **[Versioning Policy](VERSIONING.md)**
- ⚠️ **[AI Act Risk Register (RISK.md)](RISK.md)**
- 📜 **[Apache 2.0 License](LICENSE)** • **[Attributions & Dual Licensing (NOTICE)](NOTICE)** • **[Open Source Credits](CREDITS.md)**

---

*Maintained by Wilfried BARNAVON — [Releases](https://github.com/Wilfried-Barnavon-Perso/echo-framework/releases) • [Documentation](https://docs.echo-ai.eu)*
