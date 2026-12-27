# 🌌 ECHO Framework - Mémoire Sémantique : `engines/openai_compat`

> Complète [`../AGENTS.md`](../AGENTS.md) et le `AGENTS.md` racine. Toute modification DOIT préserver les invariants ci-dessous.

## 1. Identité & Rôle
- **`ENGINE_ID`** : `"openai-compat"` (`label = "OpenAI Compatible"`, `short_name = "Compat OpenAI"`). Complémentaire à `ollama-client` (ne le remplace pas).
- **Rôles** : `ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_TTS` (`media_type="audio/wav"`), `ROLE_IMAGE_GEN` (sélection `model_selection_mode = "dynamic_freeform"`).
- **Gabarits (5)** : `openai-chat`, `openai-distill`, `openai-stt`, `openai-tts`, `openai-image_gen` (`default_role_models = {}`; retrait des 8 options `model_*`, `optional_role_options` et `resolve_openai_model_tag`).
- **Bases SQLite** : `uses_user_db = True` (`engine_kv` : cache dégradation `reasoning_effort` ; `usage_ledger` : suivi PAYG sous `model_tag` réel), `uses_session_db = False`.

## 2. Inventaire des Fichiers (6 `.py`, plafond `550` LOC)
- `__init__.py` (`v6.59.5.1`, 19 LOC) : expose `ENGINE_SPEC` et `ENGINE_CLASS`.
- `constants.py` (`v6.69.5.1`, 209 LOC) : `ENGINE_SPEC` (`short_name="Compat OpenAI"`, `dynamic_freeform`, `max_instances=10`), 5 gabarits `MODELS` (`openai-tts` déclarant `tts=TtsCapabilitiesSpec(output_mime="audio/wav", voice_mode="enum", speed=0.25..4.0)`), `default_role_models = {}`, `context_window` / `max_output_tokens` (`scope="model"`), `max_inflight` (`scope="engine"`, `voice` retiré de `custom_options`), `DEFAULT_CONTEXT_WINDOW = 128_000`, `DEFAULT_MAX_INFLIGHT = 4`, `MAX_INFLIGHT_CAP = 16`, `OPENAI_STANDARD_TTS_VOICE_SPECS` / `OPENAI_STANDARD_TTS_VOICES` (triés féminines d'abord).
- `auth.py` (`v6.63.1.1`, 252 LOC) : `validate_openai_base_url` (anti-SSRF strict), `build_openai_endpoint`, `resolve_openai_credentials`, `build_openai_headers`, sonde `GET /models` (mutualisée sur `echo_http._get_global_client()` avec `follow_redirects=False` et `timeout` explicites), cache `engine_kv["model_meta:<tag>"]`.
- `codec.py` (`v6.65.3.2`, 504 LOC) : conversion bidirectionnelle ECHO ↔ `POST /chat/completions` SSE (`OpenAIStreamParser`, `stream_options: {"include_usage": true}`), `format_openai_response_schema()` (dépliage Pydantic + `additionalProperties: false`), `max_tokens` opt-in via `min(maxOutputTokens, requested_max_output)`, garde `toolCallTruncated` sur `finish_reason="length"` (abandon des `tool_calls` JSON tronqués), corrélation FIFO `tool_call_id`, `image_url` data URI base64, `response_format` (`json_schema` / `json_object`), réassemblage par `index` des deltas `tool_calls[*].function.arguments`, traduction `reasoning_content`/`reasoning` → `thought`, dégradation `degrade_reasoning_meta`, `extract_openai_usage` (`cached_tokens`, `reasoning_tokens`).
- `media.py` (`v6.67.6.1`, 279 LOC) : `openai_transcribe_stt` (`POST /audio/transcriptions`), `openai_synthesize_tts` (`POST /audio/speech` WAV filtrant `*Neural`), `openai_list_tts_voices` (`sort_tts_voices(OPENAI_STANDARD_TTS_VOICE_SPECS)`), `openai_generate_image` (`POST /images/generations` `b64_json` avec retry copie sans mutation in-place si `response_format` refusé, `POST /images/edits` multipart si images de référence) — appels mutualisés sur `echo_http._get_global_client()` avec `follow_redirects=False` et `timeout` explicites par requête.
- `driver.py` (`v6.65.3.2`, 547 LOC) : `OpenAICompatEngine(BaseEngine)`, surcharge `format_response_schema()` (`format_openai_response_schema`), `discover_models()`, `build_dynamic_model_spec()` enrichi via `models.dev`, `_resolve_model_spec`, support `(cred_user_id, cred_users_root)` (`_admin`), `resolve_effective_model_spec` (`output_detected_is_authoritative=False`), double écriture `usage_ledger` dans `_record_usage_if_present`, `call` (routage image via `role="image_gen"`), `stream` (capture `last_usage` en `finally`), médias, `get_quota_snapshot`.

## 3. Authentification, Contexte Dynamique & PAYG
- **Authentification** : `AuthSchemaSpec(mode="endpoint_bearer")` — `base_url` requise (placeholder `https://api.openai.com/v1`), `api_key` Bearer optionnelle ; `follow_redirects=False` et garde anti-SSRF identique à `ollama-client` (autonome pour respecter l'isolation inter-moteurs).
- **Concurrence & Résilience** : `parallel` par défaut (`max_inflight=4`, `serial_pipe` si `<= 1`, plafond `16`), `max_retries=2`, `base_delay_sec=2.0`, `multiplier=1.5`, `max_wait_sec=20.0`, slot libéré pendant les `asyncio.sleep`, dégradation unique pré-output sur HTTP 400 `reasoning`/`reasoning_effort`, `FatalAPIError` immédiat sur autres HTTP 400.
- **Contexte & Sortie (`resolve_effective_model_spec`)** :
  - `context_window = 0` (auto) : interroge `echo_pricing.resolve_model_context_window(model_tag)` (`limit.context` issu de `models.dev`), fallback `DEFAULT_CONTEXT_WINDOW = 128_000`.
  - `context_window > 0` (explicite) : **non bridé à `128_000`** (plafonné uniquement si `model_spec.max_input_tokens` porte un plafond admin explicite `!= DEFAULT_CONTEXT_WINDOW`).
  - `max_output_tokens = 0` (auto) : `models.dev` (`limit.output`) expose `ModelSpec.max_output_tokens` sans émettre `max_tokens` dans `/chat/completions`. Une saisie UI `> 0` n'est jamais bridée par `models.dev` (`output_detected_is_authoritative=False`). En cas de troncature JSON de `tool_calls` sous `finish_reason="length"`, l'appel corrompu est écarté et `candidate["toolCallTruncated"] = True` est posé.
- **Quotas / PAYG** : `quota_mode = "usage_ledger"`. Enregistre chaque appel sous le **`model_tag` réel** (double écriture utilisateur réel + `_admin` en mode `forced`) via `echo_pricing.resolve_model_pricing()` (`estimated_cost_usd = 0.0` si modèle inconnu, jetons et `requests_count` comptabilisés). `get_quota_snapshot()` retourne `{"mode": "usage_ledger", "totals": ..., "by_model": ...}`.

## 4. Invariants d'Isolation
- **Interdit d'importer** : `_gemini_shared`, `gemini_codeassist`, `gemini_aistudio`, `microsoft_edgetts`, `ollama_client`, `echo_auth`.
- **Budget LOC** : `<= 550` LOC par fichier (`driver.py` à `547/550`, `codec.py` à `504/550`).
- **Complémentarité** : coexiste avec `ollama-client` ; aucun repli implicite entre les deux moteurs.
