# 🌌 ECHO Framework - Mémoire Sémantique : `engines/gemini_codeassist`

> Complète [`../AGENTS.md`](../AGENTS.md) et le `AGENTS.md` racine. Toute modification DOIT préserver les invariants ci-dessous.

## 1. Identité & Rôle
- **`ENGINE_ID`** : `"gemini-codeassist"` (`label = "Gemini Code Assist (OAuth2)"`, `short_name = "Code Assist"`).
- **Rôles** : `ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_IMAGE_GEN`.
- **Affectations par défaut** : `MODEL_ATHENA` (`gemini-4-carbon-high`), `MODEL_PROMETHEUS` (`gemini-4-neon-medium`), `MODEL_APOLLO` (`gemini-helium-high`), `MODEL_ZEPHYR` / `MODEL_DIONYSOS` / `MODEL_HERMES` (`gemini-3.5-flash-lite`), `MODEL_HEPHAESTUS` (`gemini-nano-banana-3`).
- **Bases SQLite** : `uses_user_db = True` (`engine_kv`, `usage_ledger`), `uses_session_db = True` (`turn_continuity`, `call_continuity`, `thread_continuity`).

## 2. Inventaire des Fichiers (6 `.py`, plafond `550` LOC)
- `__init__.py` (`v6.51.3.1`, 19 LOC) : expose `ENGINE_SPEC` et `ENGINE_CLASS`.
- `constants.py` (`v6.69.5.1`, 244 LOC) : `ENGINE_SPEC` (`short_name="Code Assist"`), `MODELS` (`max_output_tokens=65536` sauf `gemini-nano-banana-3` à `None`), `DEFAULT_ROLE_MODELS`, `AGY_BASE_URLS`, `enable_paid_credits` (`scope="engine"`), `context_window` et `max_output_tokens` (`scope="model"`).
- `auth.py` (`v6.67.2.1`, 550 LOC) : lecture/écriture AEAD dans `identity.db::engine_credentials`, `fetch_google_user_info`, `provision_google_account` (retry 1x `httpx.ProtocolError`, extraction `ineligibleTiers`/`validationUrl` filtrée `https://`, court-circuit immédiat `VALIDATION_REQUIRED` + `action_url`, boucle re-POST `:onboardUser` sans `name` et passage miroir suivant), `log_ca_retry`, `build_next_auth_headers`, `try_refresh_oauth_401` (sans repli `auth_data`).
- `oauth_flow.py` (`v6.67.1.1`, 514 LOC) : flux OAuth2 `pkce_ssh` éphémère en mémoire (consomme `echo_ssh_tunnel.py` et `echo_pkce_server.py`), persistance AEAD directe, propagation `diag_out` (`reason_message`, `action_url` `https://`, `action_label`) vers `entry["last_result"]`, zéro `oauth_refresh_token` dans `engine_kv`.
- `quota.py` (`v6.52.11.2`, 314 LOC) : rafraîchissement et cache des quotas `windows_5h_weekly` (`:loadCodeAssist`, `:retrieveUserQuotaSummary`, fallback `:fetchAvailableModels`), formatage via `engines.helpers.format_quota_reset_time`.
- `driver.py` (`v6.69.16.1`, 417 LOC) : `GeminiCodeAssistEngine(GeminiBaseEngine)` (transport Zéro-RAM, `_resolve_model_spec`, `transcribe_stt`, 7 hooks continuité et `format_response_schema` factorisés dans `../_gemini_shared/base.py`, `merge_gemini_gen_overrides()` réutilisé), paramètre `resolved_model_spec` sur `call()`/`stream()`, support `(cred_user_id, cred_users_root)` (`_admin`) sur `call`/`stream`/`transcribe_stt`/`get_quota_snapshot` (continuité de session conservée sur `user_id` réel), `get_quota_snapshot` et `get_cached_quota_snapshot` conservés (`windows_5h_weekly`).

## 3. Authentification, Concurrence & Continuité
- **Authentification** : `AuthSchemaSpec(mode="pkce_ssh", fields=(), provider_name="Google")`.
- **Concurrence** : `parallel` (`max_inflight=4`, `min_spacing_ms=0`).
- **Résilience** : `max_retries=5`, `base_delay_sec=3.0`, `multiplier=1.5`, `max_wait_sec=60.0`, rotation de miroirs `AGY_BASE_URLS` avec verrou `endpoint_lock_min` et Auto-Heal `unlock_endpoint_url()` sur HTTP 200.
- **Paliers de service (`service_tiers`)** : `AUTO` (`FLEX` → `STANDARD` → `PRIORITY`), escalade sur HTTP `503`/`504`.
- **Options** : `enable_paid_credits` (`bool`, défaut `False`, `scope="engine"`), `context_window` (`scope="model"`, `make_context_window_option()`) et `max_output_tokens` (`scope="model"`, `make_max_output_tokens_option()`, `0 = auto` → `65536`).
- **Continuité** : `continuity_part_keys = frozenset({GEMINI_CONTINUITY_PART_KEY})` confinée dans `../_gemini_shared/continuity.py` ; `COMMIT` `engine-gemini-codeassist.db` obligatoire avant `session.db`.

## 4. Invariants d'Isolation
- **Interdit d'importer** : `gemini_aistudio`, `ollama_client`, `openai_compat`, `echo_auth`.
- **Budget LOC** : `<= 550` LOC par fichier (`driver.py` à `417/550`).
- **Zéro repli inter-moteurs** : aucune bascule silencieuse vers `gemini-aistudio` ni un autre moteur.
