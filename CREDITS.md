# 🌟 Credits and Open Source Acknowledgments

ECHO Framework is an orchestration architecture that stands on the shoulders of giants. This project could not exist without the massive contributions of the Open Source community and the research teams that publish their work under permissive licenses.

*"And to all projects, large or small, that may have been inadvertently omitted: thank you."*

---

## 1. Foundations (Tier 1)
These projects form the core backbone of the ECHO Framework.

* **[Open WebUI](https://github.com/open-webui/open-webui)**: The host ecosystem and primary interface used by the ECHO Kernel as its rendering engine and central nervous system. (Open WebUI License)
* **[Google Gemini](https://ai.google.dev/)**: Raw intelligence and deep reasoning models (Gemini 4 Carbon, Neon, Hydrogen and Gemini 3.5 / 3.1 Flash-Lite / Flash-Image) driven via **Google AI Studio**, **Code Assist**, and **Google Vertex AI** (OAuth2), complemented by local **Ollama** engines and multi-instance **OpenAI-compatible** gateways.
* **[Qdrant](https://qdrant.tech/)**: High-performance vector database engine backing "Long-Term Organic Memory" and semantic fusion. (Apache License 2.0)
* **[SQLite](https://www.sqlite.org/)**: Embedded relational database engine providing bit-perfect persistence ("Rich Shadows"). (Public Domain)
* **[Docker](https://www.docker.com/) & [Docker Compose](https://docs.docker.com/compose/)**: Containerization infrastructure ensuring ECHO's isolation, sovereignty, and portability, reinforced by **[gVisor (`runsc`)](https://gvisor.dev/)** kernel sandboxing on the coding worker and `31-docker-socket-proxy` L7 filtering. (Apache License 2.0)

---

## 2. Peripheral Components & Runtimes (Tier 2)
*(In alphabetical order)*

* **[APScheduler](https://apscheduler.readthedocs.io/)**: Advanced Python task scheduler powering recurring automations and background triggers. (MIT License)
* **[asyncssh](https://github.com/ronf/asyncssh)**: Asynchronous Python library implementing SSH2 and SFTP protocols for remote consoles and file transfers in `28-docker-client` and `ECHO-UI`. (EPL-2.0 / GPL-2.0-or-later)
* **[audioop-lts](https://github.com/AbstractUmbra/audioop)**: Backport of Python's `audioop` module for Python 3.13/3.14 audio stream processing. (PSF-2.0)
* **[Bootstrap 5.3](https://getbootstrap.com/)**: Responsive CSS/JS framework used by ECHO administration consoles and user portals. (MIT License)
* **[Bubblewrap](https://github.com/containers/bubblewrap)**: Unprivileged Linux sandboxing tool used inside `21-docker-coding-worker` to isolate user script execution. (LGPL-2.0-or-later)
* **[BunkerWeb](https://github.com/bunkerity/bunkerweb) / ModSecurity**: Web Application Firewall (WAF) protecting incoming traffic to the Docker infrastructure. (AGPL-3.0 License)
* **[CodeMirror 6](https://codemirror.net/)**: Modular and extensible code editor integrated into the ECHO Codex HUD for file editing. (MIT License)
* **[Dulwich](https://www.dulwich.io/)**: Pure-Python Git implementation used by ECHO Codex for transparent versioning of modified files. (GPL-2.0 / Apache License 2.0)
* **[edge-tts](https://github.com/rany2/edge-tts)**: Asynchronous implementation of the Microsoft Edge Read-Aloud protocol for high-fidelity multilingual neural speech synthesis without an API key. (LGPL-3.0 License)
* **[FastAPI](https://fastapi.tiangolo.com/) & [Uvicorn](https://www.uvicorn.org/)**: High-performance ASGI web framework and server powering ECHO APIs and worker services. (MIT License / BSD-3-Clause)
* **[FastMCP](https://github.com/jlowin/fastmcp) & [uv](https://github.com/astral-sh/uv)**: Python MCP server framework and ultra-fast package/runtime manager powering `23-docker-mcp-broker`. (Apache License 2.0 / MIT-or-Apache-2.0)
* **[FFmpeg](https://ffmpeg.org/)**: Multimedia processing toolkit handling audio/video encoding and decoding (including the embedded binary in `29-desktop-agent`). (GPL / LGPL)
* **[Flask](https://flask.palletsprojects.com/)**: Lightweight WSGI web framework used by internal ECHO administration and portal services. (BSD-3-Clause)
* **[Go (1.26.0)](https://go.dev/)**: Language and compiler toolchain used for standalone cross-compilation of the Windows `29-desktop-agent`. (BSD-3-Clause License)
* **[gVisor (`runsc`)](https://gvisor.dev/)**: User-space kernel sandbox enforcing strict fail-closed container isolation on `21-docker-coding-worker`. (Apache License 2.0)
* **[httpx](https://www.python-httpx.org/)**: High-performance asynchronous HTTP/2 client used for stealth requests in the Web Engine and internal pools. (BSD-3-Clause License)
* **[llama.cpp](https://github.com/ggerganov/llama.cpp)**: High-performance C/C++ inference engine running the GGUF model (`harrier-oss-v1-0.6b.f16.gguf`) of the Embedding Worker on CPU as a fallback. (MIT License)
* **[MariaDB](https://mariadb.org/)**: Relational database management system used for infrastructure and identity service persistence. (GPL-2.0 License)
* **[MarkItDown](https://github.com/microsoft/markitdown)**: Microsoft library for converting Office files (Word, Excel, PowerPoint) into structured Markdown for contextual injection. (MIT License)
* **[Microsoft / Harrier-OSS](https://huggingface.co/microsoft/Harrier-OSS-v1-0.6B)**: Multilingual embedding model executed locally (or on Edge WebGPU) to vectorize memory without sacrificing confidentiality. (MIT License)
* **[Model Context Protocol (MCP)](https://modelcontextprotocol.io/)**: Open standard adopted to build the native MCP Broker (`23-docker-mcp-broker`), enabling interoperability and inter-service communication. (Open Standard)
* **[n8n](https://n8n.io/)**: Workflow automation engine running in headless mode inside `26-docker-n8n-worker`. (Sustainable Use License)
* **[ONNX Runtime](https://onnxruntime.ai/)**: Cross-platform inference engine powering WebGPU/WASM vectorization (`harrier-oss-v1-0.6b-ONNX`) inside the native ECHO-UI WebGPU module (`EchoEdgeEmbedding`). (MIT License)
* **[Paramiko](https://www.paramiko.org/)**: Python implementation of the SSH2 protocol used for tunnels and secure remote administration (`echo_ssh_tunnel`). (LGPL-2.1-or-later)
* **[Playwright](https://playwright.dev/)**: Browser automation framework (Headless Chromium) at the heart of the autonomous browsing agent. (Apache License 2.0)
* **[Pydub](https://github.com/jiaaro/pydub)**: Python library for real-time audio buffer manipulation and normalization in the In-Process Audio Bridge. (MIT License)
* **[SearXNG](https://github.com/searxng/searxng)**: Sovereign metasearch engine preserving the privacy of the model's web searches. (AGPL-3.0 License)
* **[SvelteKit](https://svelte.dev/)**: Reactive frontend framework (`@sveltejs/kit` / `svelte`) powering the sovereign ECHO-UI interface and its native tabs. (MIT License)
* **[Twemoji](https://github.com/jdecked/twemoji)**: Open-source emoji icon library used for standardized graphical rendering. (CC-BY 4.0)
* **[Xterm.js (`@xterm/xterm`)](https://xtermjs.org/)**: Interactive terminal emulator used in ECHO-UI for local, SSH, and Windows ConPTY consoles. (MIT License)

---

## 3. Rich Visualizations, Interactive Editors & Edge Libraries (Tier 3)
*(In alphabetical order)*

* **[Apache ECharts](https://echarts.apache.org/)**: Declarative interactive charting library used in rich visual views. (Apache License 2.0)
* **[Chart.js](https://www.chartjs.org/)**: Canvas charting library for lightweight data visualizations. (MIT License)
* **[KaTeX](https://katex.org/)**: Fast math typesetting library for LaTeX rendering in chat and rich views. (MIT License)
* **[MapLibre GL](https://maplibre.org/) & [OpenFreeMap](https://openfreemap.org/)**: Open-source vector map rendering engine and open tile service for interactive geographic views. (BSD-3-Clause / ODbL)
* **[Mermaid](https://mermaid.js.org/)**: Diagramming and flowchart rendering engine for markdown and interactive documentation. (MIT License)
* **[noVNC](https://novnc.com/)**: HTML5 VNC client used for interactive remote browser/display views. (MPL-2.0)
* **[Pyodide](https://pyodide.org/)**: WebAssembly Python runtime for client-side interactive execution. (MPL-2.0)
* **[Shiki](https://shiki.style/)**: Syntax highlighter powered by TextMate grammars for code blocks and rich previews. (MIT License)
* **[Three.js](https://threejs.org/)**: WebGL/3D rendering library for interactive 3D visualizations. (MIT License)
* **[Tiptap](https://tiptap.dev/) & [Yjs](https://yjs.dev/)**: Headless rich-text editor framework and CRDT collaborative state library used in ECHO-UI. (MIT License)
* **[Vega-Lite](https://vega.github.io/vega-lite/)**: Grammar of interactive graphics for declarative statistical visualizations. (BSD-3-Clause)

---

## 4. Go Dependencies (`29-desktop-agent`) & Related Protocols
* **[`github.com/go-ole/go-ole`](https://github.com/go-ole/go-ole)**: Go bindings for COM/OLE on Windows. (MIT License)
* **[`github.com/gorilla/websocket`](https://github.com/gorilla/websocket)**: WebSocket implementation for real-time streams of the remote desktop agent. (BSD-2-Clause License)
* **[`github.com/moutend/go-wca`](https://github.com/moutend/go-wca)**: Go bindings for the Windows Core Audio API (WASAPI audio capture). (MIT License)
* **[`golang.org/x/sys`](https://pkg.go.dev/golang.org/x/sys)**: Low-level Go system primitives (Win32 calls, ConPTY). (BSD-3-Clause License)

---
*Full attributions and the dual-licensing scope are provided in [`NOTICE`](NOTICE). This document is maintained in accordance with ECHO development standards (see `AGENTS.md`).*
