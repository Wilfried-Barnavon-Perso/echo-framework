# 🌌 ECHO Framework - Mémoire Sémantique : `engines/gemini_vertex`

> Complète [`../AGENTS.md`](../AGENTS.md) et le `AGENTS.md` racine. Toute modification DOIT préserver les invariants ci-dessous.

## 1. Identité & Rôle
- **`ENGINE_ID`** : `"gemini-vertex"` (`label = "Google Vertex AI (OAuth2)"`, `short_name = "Vertex AI"`, `model_selection_mode = "dynamic_freeform"`, `max_instances = 10`).
- **Rôles** : `ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_IMAGE_GEN`.
- **Affectations par défaut (`DEFAULT_ROLE_MODELS`)** : `MODEL_ATHENA` (`gemini-4-carbon`), `MODEL_PROMETHEUS` (`gemini-4-neon`), `MODEL_APOLLO` (`gemini-helium`), `MODEL_ZEPHYR` / `MODEL_DIONYSOS` / `MODEL_HERMES` (`gemini-3.5-flash-lite`), `MODEL_HEPHAESTUS` (`gemini-nano-banana-3`).
- **Bases SQLite** : `uses_user_db = True` (`engine_kv`, `usage_ledger`), `uses_session_db = True` (`turn_continuity`, `call_continuity`, `thread_continuity`).

## 2. Inventaire des Fichiers (6 `.py`, plafond `550` LOC)
- `__init__.py` (`v6.66.0.1`, 19 LOC) : expose `ENGINE_SPEC`, `ENGINE_CLASS`, `GeminiVertexEngine`.
- `constants.py` (`v6.69.5.1`, 254 LOC) : `ENGINE_SPEC` (`short_name="Vertex AI"`, `pkce_ssh`, `dynamic_freeform`, `max_instances=10`), 5 `ModelSpec` statiques (`is_template=False`), `_FREEFORM_THINKING_SPEC` (`default_level=""`), 2 gabarits `is_template=True` (`gemini-vertex-chat`, `gemini-vertex-image_gen`), regex et constructeurs d'endpoints (`global` → `aiplatform.googleapis.com`, jamais `global-aiplatform.googleapis.com`).
- `auth.py` (`v6.68.29.1`, 404 LOC) : clés KV non secrètes (`oauth_access_token`, `oauth_last_refresh`, `user_email`, `project_id`, `location`), séparation AEAD/KV stricte (`refresh_token` exclusif à AEAD, `access_token` exclusif à `engine_kv`), `validate_vertex_fields()`, `build_vertex_headers()` (`X-Vertex-AI-LLM-Shared-Request-Type` optionnel), `_REFRESH_LOCKS` (`WeakKeyDictionary` de `WeakValueDictionary` indexé par `(safe_uid, engine_id)`), refresh avec double-check et rotation `refresh_token` AEAD.
- `oauth_flow.py` (`v6.66.0.1`, 469 LOC) : flux PKCE/SSH multi-instances indexé par `(safe_uid, engine_id)`, invalidation `refresh_token`/KV/flow si `client_id` ou `client_secret` change, sauvegarde partielle progressive, déconnexion préservant les 4 champs config, relecture fraîche AEAD avant commit KV puis AEAD.
- `discovery.py` (`v6.69.15.1`, 291 LOC) : sonde best-effort `probe_vertex_publisher_models()` (`GET v1beta1/publishers/google/models`, max 3 pages, repli gracieux sur 401/403/404/réseau), cache TTL `300s` plafonné à `512` entrées avec purge passive via `_store_discovery_cache()` indexé par `(safe_uid, engine_id, project_id, location)`, `build_vertex_model_spec()` (statique → découverte → `echo_pricing` → gabarit), `discover_vertex_models()` (part du catalogue statique, `maybe_strip_gemini_thinking()` pour `unsupported_levels`) et `record_vertex_usage()` (double écriture mode `forced`).
- `driver.py` (`v6.69.16.1`, 396 LOC) : `GeminiVertexEngine(GeminiBaseEngine)` (transport Zéro-RAM, `_resolve_model_spec`, `transcribe_stt`, 7 hooks continuité et `format_response_schema` factorisés dans `../_gemini_shared/base.py`) utilisant `self.spec.engine_id` partout, `_normalize_vertex_contents()` (`assistant` → `model`, absent → `user`), payload sans clé `serviceTier` (portée par en-tête), `resolve_effective_model_spec()` délégué à `_resolve_dynamic_effective_model_spec()`, paramètre `resolved_model_spec` sur `call()`/`stream()`, dégradation thinking en 2 étapes avec `discovered_meta`, zéro retry sur autres HTTP/SSE `400` (`FatalAPIError`), refresh `401` unique hors slot et `get_quota_snapshot()` hérité de `BaseEngine`.

## 3. Authentification, Concurrence & PAYG
- **Authentification** : `AuthSchemaSpec(mode="pkce_ssh", provider_name="Google Vertex AI")` — 4 champs : `client_id` (requis, regex `*.apps.googleusercontent.com`), `client_secret` (secret, requis), `project_id` (requis, regex GCP), `location` (optionnel, défaut `global`).
- **Concurrence** : `parallel` (`max_inflight=4`, `min_spacing_ms=0`), libération du slot pendant les `sleep` de backoff et le refresh `401`.
- **Résilience** : `max_retries=3`, `base_delay_sec=3.0`, `multiplier=1.6`, `max_wait_sec=60.0`, `rotate_cred_on_429=False`. **Zéro retry automatique sur HTTP/SSE `400`**.
- **Paliers de service (`service_tiers`)** : `AUTO` (`FLEX` → `STANDARD` → `PRIORITY`), escalade sur HTTP `503`/`504`. Transporté exclusivement par l'en-tête HTTP **`X-Vertex-AI-LLM-Shared-Request-Type`** (jamais dans le JSON).
- **Quotas / PAYG** : `quota_mode = "usage_ledger"`, tarification via `echo_pricing.resolve_model_pricing()`.
- **Continuité** : `continuity_part_keys = frozenset({GEMINI_CONTINUITY_PART_KEY})` confinée dans `../_gemini_shared/continuity.py` ; `COMMIT` `engine-<engine_id>.db` obligatoire avant `session.db`.

## 4. Invariants d'Isolation & Multi-Instances
- **Interdit d'importer** : `gemini_codeassist`, `gemini_aistudio`, `microsoft_edgetts`, `ollama_client`, `openai_compat`, `echo_auth`.
- **Budget LOC** : `<= 550` LOC par fichier (`driver.py` à `396/550`).
- **Multi-instances strict** : zéro `ENGINE_ID` en dur dans `auth.py`, `oauth_flow.py`, `discovery.py` ni `driver.py` (`self.spec.engine_id` / `engine_id` partout).
- **Zéro littéral secret synthétique** (`AIza`, `GOCSPX-`, `ya29.`).
