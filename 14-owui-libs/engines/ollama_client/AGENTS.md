# 🌌 ECHO Framework - Mémoire Sémantique : `engines/ollama_client`

> Complète [`../AGENTS.md`](../AGENTS.md) et le `AGENTS.md` racine. Toute modification DOIT préserver les invariants ci-dessous.

## 1. Identité & Rôle
- **`ENGINE_ID`** : `"ollama-client"` (`label = "Ollama (Réseau)"`, `short_name = "Ollama"`).
- **Rôles** : `ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_TTS` (`media_type="audio/wav"`), `ROLE_IMAGE_GEN` (sélection `model_selection_mode = "dynamic_freeform"`).
- **Gabarits (5)** : `ollama-chat`, `ollama-distill`, `ollama-stt`, `ollama-tts`, `ollama-image_gen` (`default_role_models = {}`; retrait des 8 options `model_*`, `optional_role_options` et `resolve_ollama_model_tag`).
- **Bases SQLite** : `uses_user_db = True` (`engine_kv` uniquement : cache `/api/show`), `uses_session_db = False`.

## 2. Inventaire des Fichiers (6 `.py`, plafond `550` LOC)
- `__init__.py` (`v6.58.0.1`, 19 LOC) : expose `ENGINE_SPEC` et `ENGINE_CLASS`.
- `constants.py` (`v6.69.5.1`, 200 LOC) : `ENGINE_SPEC` (`short_name="Ollama"`, `dynamic_freeform`, `max_instances=10`), 5 gabarits `MODELS` (`ollama-tts` déclarant `tts=TtsCapabilitiesSpec(output_mime="audio/wav", voice_mode="freeform", speed=0.5..2.0, supports_voice_refresh=True)`), `default_role_models = {}`, `context_window` / `max_output_tokens` (`scope="model"`), `max_inflight`/`keep_alive` (`scope="engine"`, `voice` retiré de `custom_options`).
- `auth.py` (`v6.63.1.1`, 294 LOC) : `validate_ollama_base_url` (anti-SSRF strict), `resolve_ollama_credentials`, `build_ollama_headers`, sonde `GET /api/tags`, cache `/api/show` (`engine_kv["model_meta:<tag>"]`) — sondes mutualisées sur `echo_http._get_global_client()` avec `follow_redirects=False` et `timeout` explicites.
- `codec.py` (`v6.69.16.1`, 371 LOC) : conversion bidirectionnelle ECHO ↔ Ollama `/api/chat`, réutilisation SSOT de `convert_declarations_to_openai_tools()` depuis `..base`, `apply_ollama_thinking_meta()`, `choose_effective_level()`, dépliage Pydantic `unwrap_response_schema()` dans `body["format"]`, `options.num_predict` opt-in via `min(maxOutputTokens, requested_max_output)`, streaming NDJSON (`parse_ollama_ndjson_line`), `resolve_ollama_think_value` et double dégradation `degrade_think_meta` (`string → bool → omission`).
- `media.py` (`v6.63.1.1`, 275 LOC) : `ollama_generate_image` (`POST /api/generate`), `ollama_transcribe_stt` (`POST /v1/audio/transcriptions`), `ollama_synthesize_tts` (`POST /v1/audio/speech` filtrant `*Neural`), `ollama_list_tts_voices` (`POST /api/show`) — appels mutualisés sur `echo_http._get_global_client()` avec `follow_redirects=False` et `timeout` explicites par requête.
- `driver.py` (`v6.69.16.1`, 527 LOC) : `OllamaClientEngine(BaseEngine)` (réutilisation SSOT de `parse_positive_int()` et `_resolve_db()`), `discover_models()` (avec `apply_ollama_thinking_meta()`), `_resolve_model_spec` via `build_dynamic_model_spec()`, `resolved_model_spec` sur `_prepare_request`/`call`/`stream`, support `(cred_user_id, cred_users_root)` (`_admin`), `resolve_effective_model_spec` (avec `apply_ollama_thinking_meta()`, sans bridage `DEFAULT_NUM_CTX` hors cache `/api/show` et plafonnement `max_output_tokens` par `cached_ctx`), `call` (routage image via `role="image_gen"`), `stream`, médias, `get_quota_snapshot`.

## 3. Authentification, Protocole & Exécution
- **Authentification** : `AuthSchemaSpec(mode="endpoint_bearer")` — `base_url` requise, `api_key` Bearer optionnelle ; `follow_redirects=False` et garde anti-SSRF sur tous les appels (bloque CRLF, schémas hors `http`/`https`, userinfo, query/fragment, `localhost`/`*.localhost`/`echo-*`/`host.docker.internal`, IP spéciales incluant IPv4-mapped IPv6 et `10.20.{40,50,60,70}.0/24`, validation DNS complète).
- **Concurrence** : `serial_pipe` par défaut (`max_inflight=1`) ; `parallel` opt-in plafonné à `MAX_INFLIGHT_CAP = 16` via `concurrency_override` ; slot libéré pendant les `asyncio.sleep`.
- **Résilience** : `max_retries=2`, `base_delay_sec=2.0`, `multiplier=1.5`, `max_wait_sec=20.0`, filet anti-400 `think` unique pré-output persisté dans `engine_kv`, `FatalAPIError` immédiat sur HTTP 400 non-`think`.
- **Contexte, Sortie & VRAM** : `options.num_ctx` envoyé en opt-in uniquement (`context_window > 0` ou plafond admin `!= DEFAULT_NUM_CTX`), `options.num_predict` émis en opt-in uniquement (`max_output_tokens > 0` ou `requested_max_output` explicite, borné par `cached_ctx`), `keep_alive` transmis sur les requêtes.
- **Quotas** : `quota_mode = "unmetered"` (`{"quota_type": "UNMETERED"}`).

## 4. Invariants d'Isolation
- **Interdit d'importer** : `_gemini_shared`, `gemini_codeassist`, `gemini_aistudio`, `microsoft_edgetts`, `openai_compat`, `echo_auth`.
- **Budget LOC** : `<= 550` LOC par fichier (`driver.py` à `527/550`).
- **Complémentarité** : coexiste avec `openai-compat` ; aucun repli implicite entre les deux moteurs.
