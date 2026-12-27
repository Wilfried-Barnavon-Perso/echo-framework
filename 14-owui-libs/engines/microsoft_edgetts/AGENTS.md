# 🌌 ECHO Framework - Mémoire Sémantique : `engines/microsoft_edgetts`

> Complète [`../AGENTS.md`](../AGENTS.md) et le `AGENTS.md` racine. Toute modification DOIT préserver les invariants ci-dessous.

## 1. Identité & Rôle
- **`ENGINE_ID`** : `"microsoft-edgetts"` (`label = "Microsoft Edge TTS"`, `short_name = "Edge TTS"`).
- **Rôle unique** : `ROLE_TTS` (modèle `"edge-tts"`, affectation par défaut `MODEL_PEITHO`).
- **Bases SQLite** : `uses_user_db = False`, `uses_session_db = False` (aucune base `.db` créée).

## 2. Inventaire des Fichiers (3 `.py`, plafond `550` LOC)
- `__init__.py` (`v6.51.3.1`, 26 LOC) : expose `ENGINE_SPEC` et `ENGINE_CLASS`.
- `constants.py` (`v6.69.5.1`, 117 LOC) : `ENGINE_SPEC` (`short_name="Edge TTS"`, `custom_options=()`, `voice`/`pitch` déplacés sur `ModelSpec.tts`), `DEFAULT_EDGE_TTS_VOICE = "en-US-AvaMultilingualNeural"`, `DEFAULT_EDGE_TTS_PITCH_HZ = -2`, `EDGE_TTS_VOICES_TTL_SEC = 21600.0`, `EDGE_TTS_VOICES_TTL_CHOICES_SEC = (3600, 21600, 43200, 86400, 604800, 0)`, `EDGE_TTS_VOICES_REFRESH_COOLDOWN_SEC = 5.0`, `LEGACY_VOICE_FALLBACK_MAP` (migration silencieuse `Vivienne`/`Denise` → `Ava`, `Remy`/`Henri` → `Andrew`), `EDGE_TTS_FALLBACK_VOICES` (21 voix `GA` actives : 6 multilingues + 15 voix 6 langues ECHO, alias `EDGE_TTS_VOICES`), `ModelSpec.tts = TtsCapabilitiesSpec(output_mime="audio/mpeg", voice_mode="enum", speed=0.5..2.0, pitch=-50..50 Hz, supports_voice_refresh=True, voice_cache_ttl_default_sec=21600, voice_cache_ttl_choices_sec=...)`.
- `driver.py` (`v6.68.0.1`, 230 LOC) : `speed_to_rate()`, `resolve_edge_voice()` et `MicrosoftEdgeTtsEngine(BaseEngine)` (`list_tts_voices(..., refresh=False, cache_ttl_sec=None)` dynamique via `edge_tts.list_voices()` avec cache mémoire par instance, mode manuel `0`, cooldown anti-rafale `5 s`, indicateur `last_voices_from_fallback`, fallback `EDGE_TTS_FALLBACK_VOICES` ou conservation du cache existant sur erreur refresh et tri `sort_tts_voices()` féminines d'abord ; `synthesize_tts` avec migration voix retirées, normalisation pitch/speed et retry `pitch="+0Hz"` avant le premier octet émis ; `get_quota_snapshot`).

## 3. Authentification, Concurrence & Quotas
- **Authentification** : `auth_schema = None` (aucune clé ni session requise).
- **Concurrence** : `parallel` (`max_inflight=4`).
- **Résilience** : `max_retries=2`, `base_delay_sec=1.0`, `multiplier=1.5`, `max_wait_sec=10.0`.
- **Quotas** : `quota_mode = "unmetered"` (`get_quota_snapshot()` retourne `{"quota_type": "UNMETERED"}`).
- **Dépendance** : bibliothèque optionnelle `edge_tts` (import protégé ; `RuntimeError` si absente lors de `synthesize_tts`).

## 4. Invariants d'Isolation
- **Interdit d'importer** : `_gemini_shared`, `gemini_codeassist`, `gemini_aistudio`, `ollama_client`, `openai_compat`, `echo_auth`.
- **Budget LOC** : `<= 550` LOC par fichier.
