# ECHO 7 Versioning Strategy

This document defines the official versioning policy for the ECHO 7 framework infrastructure and components.

## 1. Stack Version (Global Infrastructure)

The global ECHO version follows **SemVer** (`A.B.C`, with `A = 7`) and is driven exclusively by the root `VERSION` file. It represents the coherent, validated aggregate of changes made to the stack's components.

* **Format**: `A.B.C` (e.g., `5.226.18`)
* **Minor Increment (`B + 1`, `C = 0`)**: Major new features or structural architectural evolutions of the infrastructure.
* **Patch Increment (`C + 1`)**: Bug fixes, optimizations, module adjustments, or security updates.

## 2. Unified Component Versioning (`A.B.C.X`)

All ECHO components (Pipes, Filters, Tools, Actions, shared libraries, Docker services/workers, Bash/PowerShell scripts, and Docker Compose manifests) adopt a **4-segment** numbering scheme indexed to the current global version:

* **Format**: `<GLOBAL_VERSION>.<X>` (`A.B.C.X`, e.g., `5.226.18.0`)
* **Initial Conditional Inheritance (`.0`)**: When starting new work on a component, if the first 3 fields of the global version are strictly greater than those of the component (`Global[0..2] > Component[0..2]`), the component first inherits the global version with its 4th field initialized to `.0` (`A.B.C.0`), then applies its changes toward `A.B.C.X`.
* **Intra-Component Increment Granularity (`.1`, `.2`, ... `.X`)**: The 4th field increments (`+1`) on every **effective edit pass** on the component during the task:
  * `+1` on the initial modification pass (`A.B.C.0` ➔ `A.B.C.1`).
  * `+1` on every rework triggered by a failing agent test requiring code changes.
  * `+1` on every debugging or adjustment round-trip between the User and the Agent (e.g., 7 passes/reworks total ➔ `A.B.C.7`).
* **Component Retention & Deferred Global Bump ("Finally")**: The global version (`VERSION`) is the aggregate of component modifications. At task closeout:
  1. Modified components **retain their reached version `A.B.C.X`** (e.g., `5.226.18.7`) and record their summary under that number in their history.
  2. The global version (`VERSION`) is **then** incremented to `A.B.(C+1)` (Patch) or `A.(B+1).0` (Minor). Consequently, all components modified during the pass (`A.B.C.X`) automatically become older than the new global version (`Component[0..2] < Global[0..2]`), ready to inherit `<NEW_GLOBAL_VERSION>.0` on a future intervention.

### Scope of Application and Exclusions
1. **Components subject to the `A.B.C.X` format**:
   * ECHO cognitive modules (`10-owui-pipes/`, `11-owui-filters/`, `12-owui-tools/`, `13-owui-actions/`, `14-owui-libs/`) and `echo_server` (`16-docker-echo-webui/backend/echo_server/`) via the docstring frontmatter `version:` field.
   * Markdown operational manuals (`14-owui-libs/tool_guides/*.md`) via the YAML frontmatter `version:` and `updated_at:` (`YYYY-MM-DD` format) fields, updated on every documentation change or change to attached tools.
   * Docker services and workers (`20` to `30`) via the header `VERSION :` directive.
   * `Dockerfile` files (`16-docker-echo-webui/Dockerfile`, `20` to `30`, `docker-python-base`): must carry the `LABEL` block (`maintainer`, `version="A.B.C.X"`, `description`) positioned **at the very bottom of the file** (after the last `RUN` and `COPY`, right before `EXPOSE` / `CMD` / `ENTRYPOINT`) to align versioning without invalidating the upstream BuildKit cache.
   * **ECHO-UI Reload Version (`16-docker-echo-webui/UI_VERSION`)**: Any change under `16-docker-echo-webui/` (`src/`, `static/`, `svelte.config.js`, `vite.config.ts`, `scripts/`, or `backend/`) **MUST** increment `16-docker-echo-webui/UI_VERSION` (`A.B.C.X`, UTF-8 LF without trailing newline) and align `LABEL version="A.B.C.X"` in `16-docker-echo-webui/Dockerfile` and `16-docker-echo-webui/AGENTS.md`. `scripts/build-info.js::resolveUiVersion()` is the SSOT reader for both `svelte.config.js` (`/_app/version.json`) and `vite.config.ts` (`APP_VERSION`), ensuring Service Worker cache invalidation and automatic client reload (`/api/version`).
   * Infrastructure scripts (`00-echo-scripts/*.sh`, `install-hyperv.ps1`, `install-linux.sh`, `install-wsl2.sh`) and manifests (`01-config/stack-echo.yml`, `01-config/bunkerweb-stack.yml`).
   * Internal runtime variables tied to the component version (`SCRIPT_VERSION` in `install-hyperv.ps1`, `FastAPI(..., version=...)` in `30-docker-embedding-worker/app.py`).
2. **Strict exclusions**:
   * Protocol constants or third-party schema versions (`_AGY_IDE_VERSION`, `MODEL_CACHE_VERSION`, `"version"` keys in configuration JSON files).

## 3. Header Standard and Version History

Each component must maintain a standardized history block immediately below its header, subject to a **strict retention rule of the 5 most recent versions**:

```python
"""
title: ECHO Memory & RAG Tool
author: Wilfried BARNAVON
version: 5.226.18.0
description: ECHO Toolbox pour gestion RAG (Sessions & Codex).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 5.226.18.0: Alignement sur le versioning global ECHO.
```

* **Counter / History Decoupling**: During work and debugging iterations, incrementing the 4th field (`.X`) does not add lines to the history block. It is **only during final pass sealing** (just before the Patch `C+1` or Minor `B+1.0` increment of `VERSION`) that a single entry `# A.B.C.X: <concise summary>` is inserted at the top of the `# Historique des versions :` list in each modified component, summarizing all changes made to that component during the pass.
* **FIFO Cap**: If the block exceeds **5 entries**, the oldest entry is purged.

## 4. Documentation & Fractal Synchronization

On every version change:
1. **Global Documentation (`A.B.C`)**: The `VERSION` file is authoritative and its value must be reflected in `README.md` (title and badge), `README.fr.md` (title and badge), the root `AGENTS.md` footer (`Version de Stack Actuelle :` / `ECHO Framework - Version ...`), and the footers of the `docs/*.html` files (without altering the HTML DOM structure or the frozen history of the audit register `docs/20_registre_audit.html`).
2. **Fractal Semantic Memory (`AGENTS.md`)**: Every component version change (`A.B.C.X`) must be propagated to its subfolder's `AGENTS.md` file **as well as to the root `AGENTS.md`** if referenced there.

## 5. Release Manifest (Cycle Illustrations)

> [!IMPORTANT]
> The examples below are provided **solely for illustration** to demonstrate the evolution cycle between components and `VERSION`.
> **The AI agent must never add new entries to this section during version bumps.**
> The current stack version is driven exclusively by the root `VERSION` file.

**State 1 — Start of pass (Global version `5.226.18`, components aligned or older):**
```json
{
  "stack_version": "5.226.18",
  "components": {
    "echo_orchestrator.py": "5.226.18.0",
    "generalist_tools.py": "5.226.17.3"
  }
}
```

**State 2 — End of pass & Sealing (After component iterations/debugging and final `VERSION` bump):**
* `echo_orchestrator.py` (already at `5.226.18.0`) underwent 2 edit/debug passes ➔ remains at **`5.226.18.2`**.
* `generalist_tools.py` (previously at `5.226.17.3`) inherited `5.226.18.0` then underwent 1 edit pass ➔ remains at **`5.226.18.1`**.
* Each records its summary under `5.226.18.X`, then the global version bumps to **`5.226.19`**:
```json
{
  "stack_version": "5.226.19",
  "release_date": "2026-10-19",
  "description": "Pass sealing: modified components remain at 5.226.18.X and VERSION bumps to 5.226.19.",
  "components": {
    "echo_orchestrator.py": "5.226.18.2",
    "generalist_tools.py": "5.226.18.1"
  }
}
```

## 6. Update Workflow (Strict Sequential Execution)

During any code intervention, the agent must rigorously execute this 3-step sequence:

1. **Step 1: Alignment Check and Inheritance (On first touch of a component)**
   * Read the global version `A.B.C` in [`VERSION`] and compare it with the first 3 fields of the component (`Global[0..2]` vs `Component[0..2]`).
   * If `Global[0..2] > Component[0..2]`: the component immediately inherits the global base with its 4th field initialized to zero (`A.B.C.0`) before applying its first change.
   * If `Global[0..2] == Component[0..2]`: the component has already inherited the global base during the current pass; its current `.X` value is kept as the starting point.

2. **Step 2: Edit and Debug Passes (During work)**
   * Increment the 4th field (`.X` ➔ `.X+1`) on the first effective modification of the component, and again (`+1`) on each rework following a failing agent test or debugging/adjustment round-trip with the User.
   * Update the header (`version:` / `VERSION :`), any internal version constants in the file, the local subfolder `AGENTS.md`, and the root `AGENTS.md` (if the component is cited there).
   * **Do not modify** the `# Historique des versions :` block or the `VERSION` file during this step.

3. **Step 3: Sealing and Global Version Bump ("Finally", at closeout)**
   * Once all changes are validated and stabilized:
   * **Component Retention and History**: Modified components **remain at their `A.B.C.X` version**. Insert at the top of each component's `# Historique des versions :` block a single line `# A.B.C.X: <concise summary>` summarizing the pass (purge the 6th entry if > 5). Verify that all `AGENTS.md` files (local and root) accurately reflect `A.B.C.X`.
   * **Global Version Increment (`VERSION`)**: Increment the `VERSION` file synthesizing this new stack release:
     * **Patch (`A.B.C+1`)**: bug fixes, debugging, refactoring, optimizations, or component tweaks.
     * **Minor (`A.B+1.0`)**: major new features or structural architectural evolutions.
   * **Global Documentation Synchronization**: Propagate the new global version (`A.B.C+1` or `A.B+1.0`) to `README.md` (title and badge), `README.fr.md` (title and badge), the root `AGENTS.md` footer (`Version de Stack Actuelle :` / `ECHO Framework - Version ...`), and the footers of all `docs/*.html` files (regardless of count).

*Reference document for the ECHO Architecture team.*
