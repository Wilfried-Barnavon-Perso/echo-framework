# 🌟 Crédits et Remerciements Open Source

ECHO Framework est une architecture d'orchestration qui se tient sur les épaules de géants. Ce projet ne pourrait exister sans les contributions massives de la communauté Open Source et des équipes de recherche qui publient leurs travaux sous licences permissives.

*« Et à tous les projets, petits ou grands, qui auraient pu être omis par inadvertance : merci. »*

---

## 1. Les Fondations (Tier 1)
Ces projets constituent la colonne vertébrale absolue du framework ECHO.

* **[Open WebUI](https://github.com/open-webui/open-webui)** : L'écosystème hôte et l'interface principale, que le Kernel ECHO utilise comme moteur de rendu et système nerveux central. (Open WebUI License)
* **[Google Gemini](https://ai.google.dev/)** : L'intelligence brute et les modèles de raisonnement profonds (Gemini 4 Carbon / Neon / Hydrogen et Gemini 3.5 / 3.1 Flash-Lite / Flash-Image) pilotés via l'API Google AI Studio et Code Assist.
* **[Qdrant](https://qdrant.tech/)** : Le moteur de base de données vectorielle ultra-performant, supportant la "Mémoire Organique à Long Terme" et la fusion sémantique. (Apache License 2.0)
* **[SQLite](https://www.sqlite.org/)** : Le moteur de base de données relationnelle embarqué assurant la persistance bit-perfect (les "Ombres Riches"). (Public Domain)
* **[Docker](https://www.docker.com/) & [Docker Compose](https://docs.docker.com/compose/)** : L'infrastructure de conteneurisation qui garantit l'isolation, la souveraineté et la portabilité d'ECHO. (Apache License 2.0)

---

## 2. Les Composants Périphériques (Tier 2)
*(Par ordre alphabétique)*

* **[asyncssh](https://github.com/ronf/asyncssh)** : Bibliothèque Python asynchrone implémentant les protocoles SSH2 et SFTP pour les consoles distantes et les transferts de fichiers dans `28-docker-client` et `ECHO-UI`. (EPL-2.0 / GPL-2.0-or-later)
* **[Bootstrap 5.3](https://getbootstrap.com/)** : Framework CSS/JS responsive utilisé par les consoles d'administration et portails utilisateur ECHO. (MIT License)
* **[Bubblewrap](https://github.com/containers/bubblewrap)** : Outil de sandboxing Linux sans privilèges utilisé dans `21-docker-coding-worker` pour isoler l'exécution des scripts utilisateur. (LGPL-2.0-or-later)
* **[BunkerWeb](https://github.com/bunkerity/bunkerweb) / ModSecurity** : Web Application Firewall (WAF) protégeant le trafic entrant de l'infrastructure Docker. (AGPL-3.0 License)
* **[CodeMirror 6](https://codemirror.net/)** : Éditeur de code modulaire et extensible intégré au HUD de ECHO Codex pour l'édition de fichiers. (MIT License)
* **[Dulwich](https://www.dulwich.io/)** : Implémentation de Git en pur Python, utilisée par ECHO Codex pour le versioning transparent des fichiers modifiés. (GPL-2.0 / Apache License 2.0)
* **[edge-tts](https://github.com/rany2/edge-tts)** : Implémentation asynchrone du protocole Microsoft Edge Read-Aloud pour la synthèse vocale neuronale multilingue haute fidélité sans clé API. (LGPL-3.0 License)
* **[FFmpeg](https://ffmpeg.org/)** : Le couteau suisse du traitement multimédia, assurant l'encodage et le décodage audio/vidéo (incluant le binaire embarqué de `29-desktop-agent`). (GPL / LGPL)
* **[Go (1.26.0)](https://go.dev/)** : Langage et chaîne de compilation utilisés pour la cross-compilation autonome de l'agent Windows `29-desktop-agent`. (BSD-3-Clause License)
* **[httpx](https://www.python-httpx.org/)** : Client HTTP/2 asynchrone hautement performant, utilisé pour les requêtes furtives (Stealth) du Web Engine. (BSD-3-Clause License)
* **[llama.cpp](https://github.com/ggerganov/llama.cpp)** : Moteur d'inférence C/C++ haute performance exécutant le modèle GGUF (`harrier-oss-v1-0.6b.f16.gguf`) du Worker Embedding sur CPU en cas de fallback. (MIT License)
* **[MariaDB](https://mariadb.org/)** : Système de gestion de base de données relationnelle utilisé pour la persistance des services d'infrastructure et d'identité. (GPL-2.0 License)
* **[MarkItDown](https://github.com/microsoft/markitdown)** : Bibliothèque Microsoft de conversion de fichiers Office (Word, Excel, PowerPoint) en Markdown structuré pour l'injection contextuelle. (MIT License)
* **[Microsoft / Harrier-OSS](https://huggingface.co/microsoft/Harrier-OSS-v1-0.6B)** : Modèle d'embedding multilingue exécuté localement (ou sur Edge WebGPU) pour vectoriser la mémoire sans perte de confidentialité. (MIT License)
* **[Model Context Protocol (MCP)](https://modelcontextprotocol.io/)** : Standard ouvert adopté pour créer le MCP Broker natif (`23-docker-mcp-broker`), facilitant l'interopérabilité et la communication inter-services. (Open Standard)
* **[n8n](https://n8n.io/)** : Moteur d'automatisation de workflows exécuté en mode headless au sein de `26-docker-n8n-worker`. (Sustainable Use License)
* **[ONNX Runtime](https://onnxruntime.ai/)** : Moteur d'inférence multi-plateforme utilisé pour propulser la vectorisation WebGPU/WASM (`harrier-oss-v1-0.6b-ONNX`) au sein du module WebGPU natif d'ECHO-UI (`EchoEdgeEmbedding`). (MIT License)
* **[Paramiko](https://www.paramiko.org/)** : Implémentation Python du protocole SSH2 utilisée pour les tunnels et l'administration distante sécurisée (`echo_ssh_tunnel`). (LGPL-2.1-or-later)
* **[Playwright](https://playwright.dev/)** : Framework d'automatisation de navigateur (Headless Chromium) au cœur de l'agent de navigation autonome. (Apache License 2.0)
* **[Pydub](https://github.com/jiaaro/pydub)** : Bibliothèque Python pour la manipulation et la normalisation des tampons audio en temps réel dans le Pont Audio In-Process. (MIT License)
* **[SearXNG](https://github.com/searxng/searxng)** : Moteur de méta-recherche souverain préservant la confidentialité des recherches web du modèle. (AGPL-3.0 License)
* **[SvelteKit](https://svelte.dev/)** : Framework frontend réactif (`@sveltejs/kit` / `svelte`) propulsant l'interface souveraine ECHO-UI et ses onglets natifs. (MIT License)
* **[Twemoji](https://github.com/jdecked/twemoji)** : Bibliothèque d'icônes emoji open source utilisée pour le rendu graphique standardisé. (CC-BY 4.0)
* **[Xterm.js (`@xterm/xterm`)](https://xtermjs.org/)** : Émulateur de terminal interactif utilisé dans ECHO-UI pour les consoles locales, SSH et Windows ConPTY. (MIT License)

---

## 3. Dépendances Go (`29-desktop-agent`) & Protocoles Associés
* **[`github.com/go-ole/go-ole`](https://github.com/go-ole/go-ole)** : Liaisons Go pour COM/OLE sous Windows. (MIT License)
* **[`github.com/gorilla/websocket`](https://github.com/gorilla/websocket)** : Implémentation WebSocket pour les flux temps réel de l'agent bureau distant. (BSD-2-Clause License)
* **[`github.com/moutend/go-wca`](https://github.com/moutend/go-wca)** : Liaisons Go pour Windows Core Audio API (capture audio WASAPI). (MIT License)
* **[`golang.org/x/sys`](https://pkg.go.dev/golang.org/x/sys)** : Primitives système bas niveau Go (appels Win32, ConPTY). (BSD-3-Clause License)

---
*Les attributions complètes et le périmètre dual des licences figurent dans [`NOTICE`](NOTICE). Ce document est tenu à jour conformément aux standards de développement ECHO (Voir AGENTS.md).*
