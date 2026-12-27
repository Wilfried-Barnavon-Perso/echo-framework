# 🌌 ECHO Framework - Mémoire Sémantique : `engines/gemini_aistudio`

> Complète [`../AGENTS.md`](../AGENTS.md) et le `AGENTS.md` racine. Toute modification DOIT préserver les invariants ci-dessous.

## 1. Identité & Rôle
- **`ENGINE_ID`** : `"gemini-aistudio"` (`label = "Gemini AI Studio (API Key)"`, `short_name = "AI Studio"`, `model_selection_mode = "dynamic_freeform"`).
- **Rôles** : `ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_IMAGE_GEN`.
- **Affectations par défaut (`DEFAULT_ROLE_MODELS`)** : `MODEL_ATHENA` (`gemini-4-carbon`), `MODEL_PROMETHEUS` (`gemini-4-neon`), `MODEL_APOLLO` (`gemini-helium`), `MODEL_ZEPHYR` / `MODEL_DIONYSOS` / `MODEL_HERMES` (`gemini-3.5-flash-lite`), `MODEL_HEPHAESTUS` (`gemini-nano-banana-3`).
- **Bases SQLite** : `uses_user_db = True` (`engine_kv`, `usage_ledger`), `uses_session_db = True` (`turn_continuity`, `call_continuity`, `thread_continuity`).

## 2. Inventaire des Fichiers (5 `.py`, plafond `550` LOC)
- `__init__.py` (`v6.51.3.1`, 19 LOC) : expose `ENGINE_SPEC` et `ENGINE_CLASS`.
- `constants.py` (`v6.69.5.1`, 259 LOC) : `ENGINE_SPEC` (`short_name="AI Studio"`, `model_selection_mode="dynamic_freeform"`), 5 `ModelSpec` statiques (`is_template=False`, `max_output_tokens=65536` sauf `gemini-nano-banana-3` à `None`), `_FREEFORM_THINKING_SPEC` (`default_level=""`), 2 gabarits `is_template=True` (`gemini-aistudio-chat`, `gemini-aistudio-image_gen`), `DEFAULT_ROLE_MODELS`, `GOOGLE_API_BASE_URL`, `GOOGLE_API_KEY_REGEX`.
- `auth.py` (`v6.64.1.1`, 146 LOC) : `build_aistudio_headers()` (3 en-têtes : `User-Agent`, `x-goog-api-client`, `x-goog-api-key`), canonisation `secret_slots` (`load_aistudio_key_map()`), validation distante `/models`, autonomie AEAD stricte (`identity.db::engine_credentials`, zéro repli `auth_data`).
- `discovery.py` (`v6.68.29.1`, 282 LOC) : découverte paginée `probe_aistudio_models()` (`GET /models?pageSize=1000`, max 5 pages, filtre `generateContent`, exclusion `embed`/`aqa`, classification image vs chat), cache mémoire TTL `300s` plafonné à `512` entrées avec purge passive via `_store_discovery_cache()` indexé par `(safe_uid, sha256[:12])`, `get_cached_aistudio_model_meta()`, `build_aistudio_model_spec()` (priorité statique → découverte → `echo_pricing` → gabarit), `discover_aistudio_models()` (repli clé secondaire) et `record_aistudio_usage()`.
- `driver.py` (`v6.69.7.1`, 543 LOC) : `GeminiAiStudioEngine(BaseEngine)`, surcharge `format_response_schema()` (`normalize_response_schema`), `discover_models()`, `build_dynamic_model_spec()`, `resolve_effective_model_spec()` (cache/pricing + préservation surcharges admin), `_resolve_model_spec(target_model, role=None)`, paramètre `role` sur `call()`/`stream()`, support `(cred_user_id, cred_users_root)` (`_admin`), rotation de clés, double écriture `usage_ledger` et `get_quota_snapshot()`.

## 3. Authentification, Concurrence & PAYG
- **Authentification** : `AuthSchemaSpec(mode="secret_slots")` — `primary_api_key` (requise) et `secondary_api_key` (optionnelle), validées par `GOOGLE_API_KEY_REGEX`.
- **Concurrence** : `serial_pipe` (`max_inflight=1`, `min_spacing_ms=200`), avec libération du slot pendant les `sleep` de backoff.
- **Résilience** : `max_retries=3`, `base_delay_sec=4.0`, `multiplier=1.6`, `max_wait_sec=60.0`, `rotate_cred_on_429=True`. **Zéro retry automatique sur HTTP `400`** (`FatalAPIError` immédiat).
- **Paliers de service (`service_tiers`)** : `AUTO` (`FLEX` → `STANDARD` → `PRIORITY`), escalade sur HTTP `503`/`504`.
- **Options** : `context_window` (`make_context_window_option()`) et `max_output_tokens` (`make_max_output_tokens_option()`, `0 = auto` → `65536`, omis sur `ROLE_IMAGE_GEN`).
- **Quotas / PAYG** : `quota_mode = "usage_ledger"`, tarification via `echo_pricing.resolve_model_pricing()` (`0.0` si absent), `get_quota_snapshot()` retournant `{"mode": "usage_ledger", "totals": ..., "by_model": ...}`.
- **Continuité** : `continuity_part_keys = frozenset({GEMINI_CONTINUITY_PART_KEY})` confinée dans `../_gemini_shared/continuity.py` ; `COMMIT` `engine-gemini-aistudio.db` obligatoire avant `session.db`.

## 4. Invariants d'Isolation
- **Interdit d'importer** : `gemini_codeassist`, `ollama_client`, `openai_compat`, `echo_auth`.
- **Budget LOC** : `<= 550` LOC par fichier (`driver.py` à `543/550`).
- **Zéro repli inter-moteurs** : aucune bascule silencieuse vers `gemini-codeassist` ni un autre moteur.
