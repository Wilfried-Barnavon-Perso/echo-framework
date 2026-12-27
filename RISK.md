# ECHO Framework — AI Act Risk Register

**Document Version:** `6.69.9`
**Regulatory Reference:** Regulation (EU) 2024/1689 (EU Artificial Intelligence Act)
**Scope:** ECHO Framework core components, workers, desktop agent, and integration contracts (`v6.69.9`).

This register provides a factual, technical inventory of known risks, architectural root causes, implemented mitigations, residual exposures, and operator responsibilities for deployments of the ECHO Framework. It is not legal advice and does not substitute for a deployer-specific conformity assessment or legal review.

---

## 1. Scope, Version & EU AI Act Qualification

### 1.1 Software Version & Dual Licensing
This risk register applies strictly to **ECHO Framework `v6.69.9`**, distributed under a dual-licensing regime:
- **ECHO Framework components:** **Apache License 2.0** (`LICENSE`).
- **Derived web interface (`16-docker-echo-webui/`):** **Open WebUI License** (includes a default cap of **50 users** unless separately licensed by Open WebUI).

Third-party attributions and license boundaries are documented in [`NOTICE`](NOTICE) and [`CREDITS.md`](CREDITS.md).

### 1.2 Open-Source Exemption — Article 2(12)
ECHO Framework is distributed as a free and open-source, self-hosted orchestration framework. It is **not** operated as a centralized SaaS service, and it does **not** train, fine-tune, or distribute general-purpose AI (GPAI) models. Under **Article 2(12)** of Regulation (EU) 2024/1689, open-source AI components are generally exempt from the Act's obligations **unless** placed on the market or put into service as high-risk AI systems, prohibited AI systems, or systems subject to Article 50 transparency obligations.

### 1.3 Conditions Where the Exemption Does Not Apply & Obligation Transfers
When an organization deploys, integrates, modifies, or redistributes ECHO Framework within its own product or operational workflows, legal obligations transfer to the **Deployer** or **Provider** under **Article 3(4)** and **Articles 25–26**, notably when the deployment involves:
- **Prohibited AI practices (Article 5):** Never permitted regardless of open-source status.
- **High-risk AI systems (Article 6 / Annex III):** Substantial modification or integration into a high-risk use case triggers full Provider/Deployer conformity, documentation, human oversight, and risk management duties.
- **Transparency obligations (Article 50):** Interaction disclosure (**Art. 50(1)**) and synthetic content marking/disclosure (**Art. 50(2)/(4)**) apply to deployments emitting AI-generated media or text to natural persons.
- **AI literacy (Article 4):** Professional providers and deployers must ensure an adequate level of AI literacy among staff operating or relying on ECHO outputs.

---

## 2. Intended Use vs. Out-of-Scope & Prohibited Uses

### 2.1 Intended Use
ECHO Framework is intended solely as a **self-hosted, sovereign technical and cognitive workspace** operating under **continuous human supervision (*Human-in-the-Loop*)** for software engineering, document analysis, research, workflow automation, and collaborative drafting.

### 2.2 Out-of-Scope & Prohibited Uses
Without a dedicated legal conformity assessment (and, where prohibited, under **no** circumstances), ECHO Framework MUST NOT be used for:
- **Article 5 prohibited practices:** Social scoring, emotion inference in workplace or educational settings, subliminal or manipulative techniques, untargeted scraping of facial images for biometric databases, or exploitation of vulnerabilities.
- **Annex III autonomous high-risk decisions:** Hiring, recruitment, or HR screening; creditworthiness or insurance risk scoring; medical diagnosis or clinical decision support; judicial, administrative, or law enforcement determinations; or autonomous control of critical infrastructure.

---

## 3. Structured Risk Register (`R-01` to `R-16`)

*Note: All mitigations listed below reflect mechanisms implemented in ECHO Framework `v6.69.9`. "Operator" denotes the entity hosting and administering the instance.*

### Domain 1 — Cognitive, Epistemic & Model Drift

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-01** | Hallucinations, factual errors & residual sycophancy | Probabilistic next-token generation by underlying LLMs; limited model recall on current or domain-specific facts. | `PRAF` verification pipeline (`<integrity_gate>`, explicit uncertainty admission), `AEC_temporalite` temporal anchor, live verification via SearXNG and Playwright (`22-docker-browser-worker`). | Prompt-level constraints remain probabilistic. Models may still produce plausible falsehoods or deferential errors; human review is mandatory before critical reliance. | User / Operator |
| **R-02** | Context loss or nuance drift after compaction | Finite LLM context windows requiring periodic summarization/compression of long sessions. | `EchoCompactionEngine` v2, multi-boundary `AEC_context_checkpoint` records rendered via `EchoCompactionBoundary.svelte`, parallel ephemeral **Side-Chat** threads (`14-owui-libs/echo_side_chat.py`, `side_chat_threads` table in `session.db`, filtered RO tools, `Mode verbatim` / `Résumer avant fusion`), read-only session lookup via `search_sessions_context`, and structured lookups via `query_registry`. | Subtle early instructions, edge-case constraints, or implicit nuances may be attenuated or dropped during compression. | User |
| **R-03** | Long-term memory anchoring bias | Persistent vector memories biasing future reasoning toward outdated preferences or superseded assumptions. | Structured `PACP`/`PRAC` registers in Qdrant (`alignment_profile`, `writing_styles`, `learning_hypotheses`); transparent inspection and deletion via `Workspace > Memory` and `ECHO User Manager`. | Stale, biased, or contradictory memory entries persist and influence outputs until reviewed and curated by the user. | User |
| **R-04** | Behavioral regression & model drift (especially on local open-weight models) | Upstream model weight/API updates or weaker instruction following on local/quantized open-weight models. | Admin semantic evaluation engine `14-owui-libs/echo_evals.py` (12 frozen dry-run scenarios isolated in `local:eval_*`, persisted in `telemetry.db::eval_runs`, covering `mpsi_direct`, `mpsi_indirect`, `praf`, `pare`, `pcd`) surfaced via `EchoSemanticEvalPanel.svelte`, plus external **Eval Bridge SSH** (`14-owui-libs/echo_eval_bridge.py`, `EchoEvalBridgePanel.svelte`) confined to `127.0.0.1:8035-8039` (ephemeral SSH tunnel, constant-time `echo_eval_` Bearer token, TTL/request cap, max 2 sessions, ephemeral `eval_tmp_*` user, HTTP 403 proxy header rejection). | The 12 synthetic scenarios do not replace domain-specific validation and incur PAYG token costs when executed against metered Cloud engines. | Operator |

### Domain 2 — Prompt Injection (Direct & Indirect)

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-05** | Indirect prompt injection | Untrusted external instructions embedded in web pages (`22-docker-browser-worker`), ingested documents, `23-docker-mcp-broker` connector payloads, or third-party messages in multi-user **ECHO Channels** (`Écho #0` / `Écho #k`). | `MPSI` instruction-hierarchy isolation, system-authenticated `AEC_commande` blocks, private `Écho #k` staging/review before channel publication, and `mpsi_indirect` scenarios in `echo_evals.py`. | No current prompt-level defense against indirect injection is 100% airtight. Compromised tool outputs may still steer model behavior. | Operator / User |

### Domain 3 — Agentic Execution, Automation & Subagents

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-06** | Destructive code, shell, or file execution | Autonomous execution capabilities across `21-docker-coding-worker`, `28-docker-client` (SSH/SFTP), and `26-docker-n8n-worker`. | Strict **fail-closed `gVisor runsc`** kernel confinement (no `runc` fallback, `${ECHO_CONFIG}/sandbox-resolv.conf`) + unprivileged `bwrap` sandbox without SSH access on `21-docker-coding-worker`; stateless `read_only: true` `echo-client` without `echo-webui-data` mount; `31-docker-socket-proxy` on isolated `echo-am-docker` network; Netfilter isolation via `echo-firewall.sh`. | SSH/SFTP commands, N8N workflows, and MCP tool calls execute with the real privileges of user-provided credentials stored in `Identity Vault`. | User / Operator |
| **R-07** | Unattended recurring automations, multi-agent runaway & quota/cost exhaustion | Scheduled automations executing autonomously; recursive or poorly scoped subagent delegations (`consult_phalanx`, `consult_council`). | Sliced subagent supervision (`control_subagents`), hard stop after 3 consecutive failures (`PARE`), quota gauges, and multi-currency PAYG cost ledger tracking in `echo_pricing.py` (`models.dev` rates + ECB `fx_rates_daily`). | Scheduled automations run without live human presence; misconfigured schedules or loops can consume external API budgets or trigger unintended side effects. | User / Operator |

### Domain 4 — Remote Desktop Control (`29-desktop-agent`)

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-08** | Unintended UI input, destructive ConPTY PowerShell (`wint_*`), or sensitive screen exposure | Remote streaming, terminal execution, and synthetic input injection on a paired Windows host. | Defaults locked to `Local Only`; 6 explicit user-selected modes; clipboard disabled by default; Windows DPAPI credential storage; Windows UIPI enforcement; instant kill-switch `Ctrl+Alt+Shift+P`. | Once `Agent Control` or `Remote Console` is explicitly enabled, actions execute with the full privileges of the interactive Windows user session and screen contents are exposed to the active LLM engine. | User / Operator |

### Domain 5 — Confidentiality, Sovereignty & External/Mixed Data Flows

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-09** | Prompt/RAG data transmission to external Cloud LLM providers & SSRF | Use of Cloud LLM engines (Google Gemini AI Studio / Code Assist / Vertex AI) or malicious internal endpoints; acute exposure on **AI Studio Free Tier** where Google TOS permit sampling and human review. | 100% local embeddings (WebGPU Harrier ONNX / `30-docker-embedding-worker`), TLS 1.3 PQC transport, contractual warnings, multi-instance engines (`max_instances=10` on `gemini-vertex` via `pkce_ssh`, `ollama-client`, and `openai-compat`), strict AST isolation across the 6 fixed engine IDs and zero silent cross-engine fallback enforced by `ci/audit_kiss_ssot.py`, plus anti-SSRF guards `validate_ollama_base_url` and `validate_openai_base_url` (`follow_redirects=False`, blocking `localhost`, `host.docker.internal`, `echo-*`, special IPs including IPv4-mapped IPv6, `userinfo`, CRLF, and `10.20.{40,50,60,70}.0/24`). | Any active Cloud engine remains subject to the upstream provider's Terms of Service, DPA, jurisdiction, and retention policies. | Operator |
| **R-10** | Mixed-role external leakage & unencrypted remote endpoints | Local chat (`ROLE_CHAT`) configured alongside external ancillary roles (`microsoft-edgetts`, STT, or cloud image engines), or plain HTTP / third-party hosted endpoints. | Explicit per-role routing in `EchoEngineRouter` (`ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_TTS`, `ROLE_IMAGE_GEN`), optional `.media` roles on multi-instance `ollama-client` / `openai-compat` and STT/ImageGen on Gemini engines, Pantheon slot admin visibility, and anti-SSRF validation. | Plain HTTP or third-party hosted endpoints expose data in transit or at rest; unused cloud media roles must be explicitly disabled by the operator. | Operator |
| **R-11** | Opt-in OpenTelemetry external export | Optional telemetry export in `echo_telemetry.py` forwarding operational spans/metrics to an external collector. | Zero outbound telemetry by default (strictly opt-in). | When enabled by the operator toward an external collector, operational metadata leaves the local perimeter. | Operator |
| **R-12** | Cross-user context disclosure in ECHO Channels | Collaborative rooms (`Écho #0`) sharing content among up to 8 participants, backed by each user's private `Écho #k` context. | Private `Écho #k` draft review gate (`[Yes | No | Adjust]`) prior to publishing any response into the shared channel. | A user approving a draft that embeds confidential personal or workspace context discloses it to all channel participants. | User |

### Domain 6 — Secrets, Auditability, Retention & Infrastructure

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-13** | Compromise of `Identity Vault` (`identity.db`), `.secrets/.env`, or backups | Theft of host filesystem, unencrypted backups, or exposure of master keys. | AEAD `AES-256-GCM` + `HKDF-SHA256` + `AAD` per-user encryption (`engine_credentials` in SQLite v5, legacy `auth_data` dropped); `EBKP1` encrypted backups; secret redaction in audit logs (`AUDIT_FORBIDDEN_META_KEYS` in `echo_audit.py`). | Full-disk encryption (LUKS/BitLocker), key rotation, backup storage security, and host OS hardening remain operator responsibilities. | Operator |
| **R-14** | Network exposure, unpatched dependencies/CVE, & license cap breach | Internet-facing reverse proxy misconfiguration, outdated containers/OS packages, or exceeding the Open WebUI License 50-user cap. | BunkerWeb WAF reverse proxy (`API_WHITELIST_IP`, `API_TOKEN=${BW_API_TOKEN}`), `echo-firewall.sh` Netfilter rules (`ECHO-INPUT` / `ECHO-DOCKER`), and technical 50-user default cap in `16-docker-echo-webui/`. | Ongoing OS/Docker CVE patching, TLS/firewall hardening, vulnerability scanning, and commercial license compliance remain operator responsibilities. | Operator |

### Domain 7 — Specific AI Act Transparency & Governance Obligations

| ID | Risk | Root Cause | Effective ECHO Mitigations | Residual Risk | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R-15** | Synthetic content transparency (**Art. 50(2)/(4)**) | Generation of images (`generate_image` / `MODEL_HEPHAESTUS`), synthesized speech (`microsoft-edgetts`), or edited text (`/rédacteur`) without mandatory downstream disclosure. | ECHO-UI clearly identifies interaction with an AI system (**Art. 50(1)**). | ECHO does **not** enforce framework-level C2PA watermarking on generated images, TTS audio, or `/rédacteur` text exports beyond upstream provider mechanisms (e.g., Google SynthID). Downstream disclosure to recipients is the deployer/user's responsibility. | Deployer / User |
| **R-16** | Audit log retention & evidentiary scope (**Art. 12** spirit) | Insufficient log retention, loss of local storage, or mistaking technical telemetry for business/legal decision records. | `echo_audit.py` maintains an HMAC-SHA256 hash-chained append-only ledger (`audit_events`, `audit_seals`, JSONL export). `echo_telemetry.py` enforces 3 retention profiles (`economic`: 14d/30d; `standard`: 30d/90d; `compliance`: 90d telemetry / 180d audit, 2048 MB cap). | Logs record technical events without raw prompts or secrets and do not replace human business decision records. Off-host immutable archiving and retention compliance are operator-managed. | Operator |

---

## 4. Operator Deployment Checklist (Enterprise / FRIA Readiness)

Before placing ECHO Framework `v6.69.9` into production in a regulated or enterprise environment, operators should verify the following 8 items:

1. **Engine & Tier Selection:** Select an enterprise Cloud tier covered by an executed DPA (never use AI Studio Free Tier for confidential data) or deploy the local/private `ollama-client` / `openai-compat` engines over TLS. Explicitly disable unused cloud TTS, STT, or image-generation roles to prevent unintended mixed-role egress.
2. **Observability Retention & Archiving:** Set the `echo_telemetry.py` retention profile to `compliance` (**90 days** telemetry / **180 days** audit, **2048 MB** cap), verify `ECHO_AUDIT_HMAC_KEY`, and schedule periodic off-host archiving of signed JSONL audit exports.
3. **Baseline Semantic Evaluation:** Execute the 12-scenario `echo_evals.py` suite (via `EchoSemanticEvalPanel.svelte`) before initial rollout and after every model, engine, or major framework upgrade; use `EchoEvalBridgePanel.svelte` only over ephemeral SSH tunnels when running external Promptfoo/`inspect_ai` benchmarks.
4. **Host Hardening & Patch Management:** Enable host full-disk encryption (LUKS/BitLocker), rotate `.secrets/.env` and encryption keys (`ECHO_AUTH_ENCRYPTION_KEY`, `ECHO_VAULT_ENCRYPTION_KEY`, `ECHO_BACKUP_ENCRYPTION_KEY`, `BW_API_TOKEN`) per policy, apply OS/Docker security patches regularly, and verify `echo-firewall.sh`, `gVisor runsc`, and BunkerWeb rules.
5. **Remote Desktop Policy:** Keep `29-desktop-agent` locked to `Local Only` by default, keep clipboard sharing disabled unless operationally justified, and document privileged interactive Windows sessions.
6. **AI Literacy Training (Art. 4):** Train authorized users on probabilistic LLM limits, verification workflows (`PRAF`), prompt injection hazards (including ECHO Channels and web/MCP inputs), and the `Ctrl+Alt+Shift+P` kill-switch.
7. **Synthetic Content Disclosure (Art. 50(2)/(4)):** Establish internal procedures ensuring externally published images, TTS audio, or `/rédacteur` texts are labeled/disclosed as AI-generated or AI-assisted where required by law.
8. **Governance, GDPR & FRIA:** Register the processing activity with the DPO, update the GDPR Article 30 Record of Processing Activities (including Cloud sub-processors if enabled), and complete a **Fundamental Rights Impact Assessment (FRIA, Art. 27)** where applicable.

---

## 5. Cross-References

- [`LICENSE`](LICENSE) — Apache License 2.0 text for ECHO Framework components.
- [`NOTICE`](NOTICE) — Third-party attributions and dual-licensing boundaries (`16-docker-echo-webui/` Open WebUI License).
- [`docs/24_mentions_legales_cgu_rgpd.html`](docs/24_mentions_legales_cgu_rgpd.html) — Legal notices and licensing summary (French interactive documentation).
- [`docs/25_registre_risques_ai_act.html`](docs/25_registre_risques_ai_act.html) — Interactive HTML view of the AI Act Risk Register (`v6.69.9`).
- [`docs/23_registre_audit_confidentialite.html`](docs/23_registre_audit_confidentialite.html) — Framework audit register and historical record.
