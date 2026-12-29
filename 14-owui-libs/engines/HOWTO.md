---
version: 6.69.16.1
updated_at: 2026-12-29
title: HOWTO — Créer un nouveau moteur dans 14-owui-libs/engines
---

# HOWTO : Créer un nouveau moteur (`14-owui-libs/engines`)

Ce guide décrit le contrat réel d'ajout d'un moteur IA (LLM, distillation, STT, TTS ou image) dans ECHO Framework, basé strictement sur l'état actuel du code source.

> **Source de vérité** : [`specs.py`](./specs.py), [`base.py`](./base.py), [`runtime.py`](./runtime.py), [`engine_db.py`](./engine_db.py), [`helpers.py`](./helpers.py), [`__init__.py`](./__init__.py), ainsi que les routeurs `llm_auth.py` / `models_admin.py` et l'UI (`LlmAuth.svelte`, `EchoAdminModels.svelte`).

---

## 1. Principe & arborescence cible

L'auto-découverte (`discover_engines()` dans [`__init__.py`](./__init__.py)) scanne tous les sous-dossiers directs de `14-owui-libs/engines/` par ordre alphabétique.

- **Inclus** : tout sous-dossier contenant un `__init__.py` qui expose :
  - `ENGINE_SPEC` : instance de `EngineSpec` ;
  - `ENGINE_CLASS` : sous-classe concrète de `BaseEngine`.
- **Ignoré** : tout dossier commençant par `_` (ex. `_gemini_shared`) ou sans `__init__.py`.
- **Singleton** : `get_engine(engine_id)` instancie `ENGINE_CLASS(_ENGINE_SPECS[engine_id])` une seule fois en cache. `__init__` doit donc accepter `spec: EngineSpec = ENGINE_SPEC` et appeler `super().__init__(spec)`.

### Arborescence d'un moteur

```text
14-owui-libs/engines/<mon_moteur>/
├── __init__.py      # Exporte ENGINE_SPEC et ENGINE_CLASS
├── constants.py     # ENGINE_ID, MODELS, DEFAULT_ROLE_MODELS, ENGINE_SPEC
├── auth.py          # Optionnel : résolution & validation des credentials
└── driver.py        # Classe héritant de BaseEngine
```

### Règles structurelles impératives

| Règle | Détail vérifié |
| :--- | :--- |
| Format de `engine_id` | Regex stricte `^[a-z0-9][a-z0-9_-]{1,48}$` (`engine_db.py:28`). |
| Budget LOC | `MAX_LOC_ENGINE_FILE = 550` lignes max par fichier Python (`audit_kiss_ssot.py`). |
| Isolation inter-moteurs | Un moteur ne doit jamais importer un autre moteur (ni `_gemini_shared` si non-Gemini). |
| Étanchéité SSOT | Littéraux de signature Gemini interdits hors `_gemini_shared/continuity.py` (`audit_kiss_ssot.py:20-24`). |
| Aucune bascule implicite | Les replis/cascades restent dans les modèles déclarés sur le moteur actif. |
| Sérialisation JSON | `spec.to_public_dict()` doit passer `json.dumps` / `json.loads` à l'identique. |
| Séparation SQLite v5 | `COMMIT` sur `engine-<moteur>.db` **toujours avant** `session.db`. `session.db` reste 100 % agnostique ; `identity.db::auth_data` est supprimée (`OBSOLETE_TABLES`, migration `013_drop_legacy_auth_data.py`). |
| Loi de découpage auth moteur | `auth.py` (stockage/lecture AEAD exclusif dans `identity.db::engine_credentials`, validation distante et provisioning compte fournisseur), `oauth_flow.py` si `pkce_ssh` / flux interactif (orchestration **en mémoire uniquement**, primitives `echo_ssh_tunnel.py` + `echo_pkce_server.py`, persistance AEAD + quota best-effort), `quota.py` si jauge/crédits (`engines.helpers.format_quota_reset_time`), `driver.py` ≤ `550` LOC (`MAX_LOC_ENGINE_FILE`). |
| Interdictions absolues (`ci/audit_kiss_ssot.py`) | Existence de `echo_auth.py`, tout import `echo_auth`, toute utilisation de `identity.db::auth_data` (supprimée en Schéma v5), et tout littéral secret synthétique (`AIza...`, `GOCSPX-...`, `ya29....`) dans les `.py` versionnés. |
| Agnosticisme UI strict | Les descripteurs `specs.py` (`EngineSpec`, `ModelSpec`, `OptionSpec`, `AuthSchemaSpec`, `quota_mode`, `model_selection_mode`) et `logical_models` sont le fondement unique de l'affichage dans `ECHO-UI` : zéro branche par `engine_id`, fournisseur ou clé d'option côté SvelteKit (hors `ENGINE_AUTH_OVERRIDES` exceptionnel dans `registry.ts`). Tout besoin d'affichage supplémentaire se déclare dans `specs.py` (contrôlé par `audit_kiss_ssot.py` et `test_ui_multi_engine.py`). |

---

## 2. Référence complète des champs (statut réel de câblage)

Légende des statuts :
- **Câblé** : consommé de bout en bout par le runtime, le backend et/ou l'UI.
- **Partiel / Piège** : consommé avec restriction ou comportement surprenant (lire la remarque).
- **Non câblé** : stocké/exposé dans `to_public_dict()` mais ignoré par le runtime actuel.

### 2.1 `EngineSpec` (`specs.py:443-481`)

| Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `engine_id` | `str` | **Obligatoire** | Identifiant unique (`^[a-z0-9][a-z0-9_-]{1,48}$`), clé de DB `engine-<id>.db` et de config. | **Câblé** |
| `label` | `str` | **Obligatoire** | Libellé lisible affiché dans l'admin et le sélecteur. | **Câblé** |
| `short_name` | `str` | **Obligatoire** | Nom court non vide affiché systématiquement dans les statuts Cortex (validé dans `__post_init__`, exposé dans `to_public_dict()`, dérivé en `"<short_name> #<k>"` par `build_derived_engine_spec()`). | **Câblé** (`specs.py`, `instances.py`, `helpers.format_model_status_display`) |
| `roles` | `frozenset[str]` | **Obligatoire** | Sous-ensemble de `ROLE_CHAT`, `ROLE_DISTILL`, `ROLE_STT`, `ROLE_TTS`, `ROLE_IMAGE_GEN`. | **Câblé** (`ROLE_IMAGE_GEN` implémentée optionnellement via `.media` sur `ollama-client` / `openai-compat`) |
| `models` | `dict[str, ModelSpec]` | **Obligatoire** | Catalogue des modèles techniques exposés par le moteur (clé = `model.id`). | **Câblé** |
| `default_role_models` | `dict[str, str]` | **Obligatoire** | Associe chaque clé logique (`MODEL_ATHENA`, `MODEL_PROMETHEUS`, `MODEL_APOLLO`, `MODEL_ZEPHYR`, `MODEL_DIONYSOS`, `MODEL_HERMES`, `MODEL_PEITHO`, `MODEL_HEPHAESTUS`) à une clé de `models`. | **Câblé** |
| `auth_schema` | `Optional[AuthSchemaSpec]` | Optionnel (`None`) | Schéma d'authentification (`provider_name` optionnel pour l'OAuth). `None` ⇒ `has_active_credentials()` retourne `True`. | **Câblé** (façade pure `BaseEngine` + `Settings/llm_auth/registry.ts`, voir §2.4) |
| `concurrency` | `ConcurrencySpec` | Optionnel (défaut `parallel(4)`) | Stratégie de concurrence par `(user_id, engine_id)` (surchargeable par appel via `concurrency_override` dans `EngineScheduler.slot()`). | **Câblé** (anti-famine `ECHO_SERIAL_PIPE_STARVATION_SEC = 30.0` et clé de cache 5 éléments dans `runtime.py`) |
| `resilience` | `ResilienceSpec` | Optionnel (défauts §2.8) | Paramètres de reprise, rotation de credentials et miroirs. | **Câblé** (via `EngineResilienceRunner` dans le pilote) |
| `service_tiers` | `Optional[ServiceTierSpec]` | Optionnel (`None`) | Paliers de service (`FLEX`/`STANDARD`/`PRIORITY`, mode `AUTO`). | **Câblé** (`PantheonBindingsTable.svelte`) |
| `custom_options` | `tuple[OptionSpec, ...]` | Optionnel (`()`) | Options déclaratives scopées via `OptionSpec.scope` (`"engine"` persistées sous `ENGINE_OPTIONS:<engine_id>`, `"model"` dans `pantheon[key].params`, ex. `make_context_window_option(scope="model")` et `make_max_output_tokens_option()` avec `roles=(ROLE_CHAT, ROLE_DISTILL)`, `0 = Auto`, plancher `256`). | **Câblé** (`SchemaOptionsForm.svelte`, 100 % agnostique moteur) |
| `model_selection_mode` | `Literal["static", "dynamic_freeform"]` | Optionnel (`"static"`) | Pilote l'UI (`<select>` vs combobox + découverte dynamique via `BaseEngine.discover_models(role)`). En `dynamic_freeform` avec `default_role_models` (ex. `gemini-aistudio`), la cascade d'héritage suit `moteur < admin < user` en `per_user` et `moteur < admin` en `forced` (placeholder UI sans copie forcée en DB, modèles réels non-gabarit préservés dans `spec.models`). | **Câblé** (`PantheonBindingsTable.svelte`, `EchoEngineRouter`, `models_admin.py`, `llm_auth.py`) |
| `max_instances` | `int` | Optionnel (`1`) | Active la résolution paresseuse d'instances dérivées `<base_id>-2 .. <base_id>-<max_instances>` via [`instances.py`](./instances.py) (`10` sur `ollama-client` et `openai-compat`) sans polluer `discover_engines()` / `list_engine_specs()`. | **Câblé** (`specs.py`, `instances.py`, `admin_config.py`, `__init__.py`, `EchoStateManager`, `echo_pricing`, `echo_ui`, `echo_evals`, `echo_eval_bridge`, routeurs REST `models_admin.py` / `llm_auth.py` et UI agnostique `EngineCard.svelte` / `EchoAdminModels.svelte` / `LlmAuth.svelte`) |
| `uses_user_db` | `bool` | Optionnel (`False`) | Crée `users/{uid}/engine-<id>.db` (`engine_kv`, `usage_ledger`). | **Câblé** |
| `uses_session_db` | `bool` | Optionnel (`False`) | Crée `users/{uid}/chats/{cid}/engine-<id>.db` (`*_continuity`). | **Câblé** |
| `quota_mode` | `Literal["windows_5h_weekly", "usage_ledger", "unmetered"]` | Optionnel (`"unmetered"`) | Mode de suivi et d'affichage du quota. | **Câblé** (via `get_cached_quota_snapshot()` / `get_quota_snapshot()` sur `BaseEngine` et `EngineQuotaPanel.svelte`) |
| `continuity_part_keys` | `frozenset[str]` | Optionnel (`frozenset()`) | Clés propriétaires de continuité agrégées par `get_all_continuity_part_keys()`. | **Câblé** |

> **Gouvernance Panthéon v2 (Option 2 — depuis `v6.62.0`)** : chacun des 8 slots logiques (`MODEL_ZEPHYR`..`MODEL_HEPHAESTUS`) résout indépendamment `(engine_id, model_id, params)` sans verrou `CHAT_ENGINE` ni scellement inter-tours. En mode `forced`, les identifiants sont lus exclusivement dans le stockage central administrateur (`ECHO_ADMIN_CRED_UID = "_admin"`, `ECHO_SYSTEM_ENGINES_ROOT`) ; en mode `per_user`, l'utilisateur hérite du défaut admin mais utilise exclusivement ses propres identifiants (aucun repli `_admin`).

### 2.2 `ModelSpec` (`specs.py:236-265`)

| Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `str` | **Obligatoire** | Identifiant technique envoyé à l'API fournisseur. | **Câblé** |
| `label` | `str` | **Obligatoire** | Nom affiché dans l'UI / admin (surchargeable par admin). | **Câblé** |
| `roles` | `frozenset[str]` | **Obligatoire** | Rôles supportés par ce modèle précis. | **Câblé** |
| `max_input_tokens` | `Optional[int]` | Optionnel (`None`) | Limite de contexte d'entrée (jauge, compaction, `AEC_REMINDERS` dynamiques, surchargeable admin puis plafonnée par `BaseEngine.resolve_effective_model_spec()` via `context_window` `[8192..max_input_tokens]`). | **Câblé** |
| `max_output_tokens` | `Optional[int]` | Optionnel (`None`) | Plafond de sortie selon la hiérarchie 3 niveaux (`UI > 0` > valeur `ModelSpec` moteur ex. `65536` Gemini > auto-détection informative `models.dev` avec omission sur le fil HTTP à `0 = Auto`, et `None` en `static` = paramètre proscrit ex. `gemini-nano-banana-3`). | **Câblé** |
| `default_utility_output_tokens` | `Optional[int]` | Optionnel (`8192`) | Plafond indicatif pour appels utilitaires. | **Non câblé** |
| `thinking` | `Optional[ThinkingSpec]` | Optionnel (`None`) | Mapping des niveaux de raisonnement. | **Câblé** (`default_thinking_level` admin appliqué dans `helpers.py` via `apply_admin_overrides_to_model_spec` / `apply_admin_overrides_to_engine_dict`) |
| `sampling_params` | `frozenset[str]` | Optionnel (`frozenset()`) | Liste déclarative des paramètres d'échantillonnage acceptés. | **Non câblé** |
| `modalities` | `frozenset[str]` | Optionnel (`frozenset({"text"})`) | Modalités déclarées (`text`, `image`, `audio_in`, `audio_out`, etc.). | **Câblé** (exposé) |
| `role_params` | `dict[str, Any]` | Optionnel (`{}`) | Paramètres libres propres au rôle/moteur (ex. voix TTS, `imageConfig`). | **Spécifique moteur** (consommé par votre pilote ; les helpers Gemini le lisent pour Gemini) |
| `pricing` | `Optional[PricingSpec]` | Optionnel (`None`) | Tarif USD / 1M tokens (`input_per_1m_usd`, `cached_per_1m_usd`, `output_per_1m_usd`). | **Partiel / Piège** (surcharge admin `pricing` appliquée dans le dict public, pas dans `resolve_binding`) |
| `is_template` | `bool` | Optionnel (`False`) | Marque un gabarit de rôle (exposé dans `to_public_dict()`), exclu de `discover_models()`, `_valid_engine_role_model()` et `_resolve_model_failsafe()`, cloné avec `is_template=False` par `build_dynamic_model_spec()`. | **Câblé** (`specs.py`, `base.py`, `admin_config.py`, `echo_evals.py`, `PantheonBindingsTable.svelte`) |

### 2.3 `ThinkingSpec` (`specs.py:85-175`)

| Champ | Type | Obligatoire / Défaut | Rôle |
| :--- | :--- | :--- | :--- |
| `mode` | `Literal["levels", "budget", "effort"]` | **Obligatoire** | Représentation côté fournisseur. |
| `mapping` | `dict[str, Any]` | **Obligatoire** | Clés prises dans `THINKING_LEVELS_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh")`, valeurs natives fournisseur (`"none"` désactive le raisonnement sur `ollama-client` / `openai-compat` ; migration ascendante `"minimal" -> "none"` côté routeur sur moteurs libres sans `"minimal"`). |
| `default_level` | `str` | Optionnel (`""`) | Niveau nominal si non spécifié. Si `""` et aucun `thinking_level` explicite (modèle libre), `thinkingConfig` est omis de la requête et l'UI affiche `"auto"` ; les modèles non-template conservent une validation stricte. |
| `streams_thoughts` | `bool` | Optionnel (`True`) | Indique si les pensées sont streamées. |

Comportement de `choose_effective_level(requested_level, policy, boost, is_fallback_cascade)` et `resolve(...)` :
- Mode **Auto** (`default_level=""` et aucun `requested_level` explicite) : `choose_effective_level()` retourne `None` au repos (omission de `thinkingConfig` sauf `includeThoughts` explicite, laissant le moteur choisir dynamiquement). Sous politique active (`"CUT"`, `"BOOST"`, `"MAX"`, `"AUTO"` + `boost=True` ou `is_fallback_cascade=True`), le pivot `"medium"` est utilisé avant d'appliquer l'ajustement.
- `_choose_level(...)` est conservé pour compatibilité interne et retourne toujours une chaîne canonique (plus bas niveau actif si `default_level=""`).
- Clamp vers le niveau supporté le plus proche (inférieur en cas d'égalité, hors `"none"` pour tout niveau actif).
- Plancher actif dans `"CUT"` (ne descend jamais sur `"none"` si un niveau actif existe).
- Court-circuit immédiat si le niveau résolu est `"none"` (aucune politique `"AUTO"`/`boost`, `"CUT"`, `"BOOST"`, `"MAX"` ni `is_fallback_cascade` ne le réactive, et `can_auto_boost()` renvoie `False`).
- Politiques : `"AUTO"` (`+1` cran si `boost=True`), `"CUT"` (`-1`), `"BOOST"` (`+1`), `"MAX"` (dernier niveau), `"DEFAULT"` (inchangé).
- Si `is_fallback_cascade=True` : plancher forcé sur `"high"` (ou dernier niveau supporté).

> **Capacités thinking & auto-dégradation** : sur `ollama-client`, `"none"` est isolé des niveaux actifs (omission propre si non supporté, jamais de clamp actif vers `"none"`). Sur `openai-compat`, un rejet HTTP 400 de `"none"` est isolé dans `unsupported_efforts` sans désactiver `reasoning_supported`. Sur `gemini-aistudio` / `gemini-vertex`, la logique vit dans `_gemini_shared/thinking.py` (`THINKING_META_VERSION = 2`) : un HTTP 400 rejetant un niveau précis (ou un bord `"minimal"`/`"xhigh"` sur modèle `thinking_supported=True`) élague d'abord ce niveau dans `engine_kv` (`model_meta:<id>.unsupported_levels`) puis retire `thinking` seulement en 2e étape (`thinking_supported=False`, `thinking_meta_v=2`). Les anciennes entrées v1 sans `thinking_meta_v` sont ignorées (auto-heal).

### 2.4 `AuthSchemaSpec` & `AuthFieldSpec` (`specs.py:269-304`)

| Dataclass.Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `AuthSchemaSpec.mode` | `Literal["secret_slots", "pkce_ssh", "endpoint_bearer"]` | **Obligatoire** | Type de formulaire / flux auth. | **Câblé** : `llm_auth.py` délègue intégralement à `BaseEngine` (`start_auth_flow` / `cancel_auth_flow`). Côté UI, `Settings/llm_auth/registry.ts` associe chaque mode à son composant (`PkceSshAuth.svelte` générique ou `SecretFieldsAuth.svelte`), avec surcharge prioritaire par `engine_id` via `ENGINE_AUTH_OVERRIDES`. Lorsque `auth_schema.fields` est non vide en mode `pkce_ssh`/`oauth2_pkce`, `PkceSshAuth.svelte` rend génériquement `SecretFieldsAuth.svelte` (avec `isGroupedMode` activé aussi pour `pkce_ssh`/`oauth2_pkce`) et désactive le bouton Connect tant que tous les champs `required` ne sont pas configurés (`oauth_fields_required`). |
| `AuthSchemaSpec.provider_name` | `Optional[str]` | Optionnel (`None`) | Nom lisible du fournisseur OAuth affiché par `PkceSshAuth.svelte` (clés i18n `oauth_*_provider`, repli `oauth_*_generic` si absent). | **Câblé** |
| `AuthSchemaSpec.fields` | `tuple[AuthFieldSpec, ...]` | Optionnel (`()`) | Liste des champs demandés. | **Câblé** |
| `AuthFieldSpec.key` | `str` | **Obligatoire** | Clé JSON persistée dans `identity.db::engine_credentials`. | **Câblé** : `get_auth_status()` renvoie `fields: {key: {configured, masked}}` consommé directement par `SecretFieldsAuth.svelte` (multi-champs inclus) ; `DELETE /engines/{id}/credentials?field_key=...` cible directement la clé. |
| `AuthFieldSpec.label_i18n` | `str` | **Obligatoire** | Clé plate `echo.engines.<id>.<champ>` présente dans les 6 langues. | **Câblé** (vérifié par `test_ui_multi_engine.py`) |
| `AuthFieldSpec.secret` | `bool` | Optionnel (`True`) | Masquage visuel dans l'UI (`-webkit-text-security: disc`). | **Câblé** |
| `AuthFieldSpec.required` | `bool` | Optionnel (`True`) | Champ requis. | **Câblé** (indicateur `*` et attribut HTML `required` dans `SecretFieldsAuth.svelte` ; revalider côté backend dans `validate_credentials()`) |
| `AuthFieldSpec.pattern` | `Optional[str]` | Optionnel (`None`) | Regex de validation. | **Partiel / Piège** : validé JS côté client (`new RegExp(pattern)`) ; revalider côté backend dans `validate_credentials()`. |

### 2.5 `OptionSpec` (`specs.py:307-363`)

| Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `key` | `str` | **Obligatoire** | Clé transmise dans `options` à `call()`/`stream()`. | **Câblé** (`SchemaOptionsForm.svelte` : `scope="engine"` dans `EngineCard.svelte`, `scope="model"` filtré par `roles` dans `PantheonBindingsTable.svelte`) |
| `label_i18n` | `str` | **Obligatoire** | Clé plate dans les 6 fichiers `locales/*.json`. | **Câblé** (vérifié par `test_ui_multi_engine.py`) |
| `kind` | `Literal["bool", "enum", "int", "str"]` | **Obligatoire** | Type de contrôle UI. | **Câblé** (tous moteurs via `SchemaOptionsForm.svelte` selon `scope`/`roles`) |
| `default` | `Any` | **Obligatoire** | Valeur par défaut. | **Câblé** |
| `choices` | `tuple[str, ...]` | Optionnel (`()`) | Valeurs autorisées pour `kind="enum"`. | **Câblé** |
| `placeholder` | `Optional[str]` | Optionnel (`None`) | Texte indicatif affiché dans le champ. | **Câblé** (`SchemaOptionsForm.svelte`) |
| `scope` | `Literal["engine", "model"]` | Optionnel (`"engine"`) | Rattachement carte moteur (`EngineCard.svelte`) vs slot Panthéon (`PantheonBindingsTable.svelte`). | **Câblé** (`SchemaOptionsForm.svelte`) |
| `roles` | `tuple[str, ...]` | Optionnel (`()`) | Filtrage des rôles pour les options `scope="model"`. | **Câblé** (`PantheonBindingsTable.svelte`) |
| `min_value` / `max_value` / `step` | `Optional[int]` | Optionnel (`None`) | Bornes et pas numériques exposés sous `min` / `max` / `step` dans `to_public_dict()`. | **Câblé** (`SchemaOptionsForm.svelte`) |
| `description_i18n` | `Optional[str]` | Optionnel (`None`) | Clé i18n d'aide affichée sous le contrôle. | **Câblé** (`SchemaOptionsForm.svelte`) |
| `choice_labels` | `tuple[tuple[str, str], ...]` | Optionnel (`()`) | Libellés humains des options `enum` (exposés en `dict` dans `to_public_dict()`). | **Câblé** (`SchemaOptionsForm.svelte`) |
| `low_value_warning_i18n` / `low_value_warning_roles` / `low_value_threshold` | `Optional[str]` / `tuple[str, ...]` / `Optional[int]` | Optionnel (`None` / `()` / `None`) | Avertissement conditionnel sous un seuil numérique pour les rôles ciblés. | **Câblé** (`SchemaOptionsForm.svelte`) |

### 2.6 `ServiceTierSpec` (`specs.py:375-391`)

| Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `tiers` | `tuple[str, ...]` | **Obligatoire** | Noms logiques affichés (ex. `("FLEX", "STANDARD", "PRIORITY")`). | **Câblé** (`PantheonBindingsTable.svelte`) |
| `default_tier` | `str` | **Obligatoire** | Valeur initiale (ex. `"AUTO"`). | **Câblé** |
| `auto_cascade` | `tuple[str, ...]` | **Obligatoire** | Ordre d'escalade quand `requested_tier` vaut `None` ou `"AUTO"`. | **Câblé** |
| `wire_map` | `dict[str, Optional[str]]` | **Obligatoire** | Traduction nom logique → valeur API (`None` = omettre le champ). | **Câblé** |
| `escalate_codes` | `frozenset[int]` | Optionnel (`{503, 504}`) | Codes HTTP déclenchant l'escalade de palier. | **Câblé** |

### 2.7 `ConcurrencySpec` (`specs.py:395-407`)

| Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `mode` | `Literal["serial_pipe", "parallel"]` | Optionnel (`"parallel"`) | `"serial_pipe"` : file FIFO ordonnée par `(lane, seq)` (`LANE_INTERACTIVE=0`, `LANE_SUBAGENT=1`, `LANE_BACKGROUND=2`). `"parallel"` : `asyncio.Semaphore`. | **Câblé** |
| `max_inflight` | `int` | Optionnel (`4`) | Nombre de requêtes parallèles (ignoré si `"serial_pipe"`, toujours 1). | **Câblé** |
| `min_spacing_ms` | `int` | Optionnel (`0`) | Espacement minimal entre requêtes en mode `"serial_pipe"`. | **Câblé** |

> En mode `"serial_pipe"`, le tri `(lane, seq)` est toujours actif ; l'anti-famine temporel (promotion FIFO) est gouverné globalement par `ECHO_SERIAL_PIPE_STARVATION_SEC = 30.0` (`echo_constants.py`).

### 2.8 `ResilienceSpec` (`specs.py:411-440`)

| Champ | Type | Obligatoire / Défaut | Rôle | Statut réel |
| :--- | :--- | :--- | :--- | :--- |
| `max_retries` | `int` | Optionnel (`3`) | Tentatives par credential/palier. | **Câblé** (si pilote utilise `EngineResilienceRunner`) |
| `base_delay_sec` | `float` | Optionnel (`3.0`) | Délai initial de backoff exponentiel. | **Câblé** |
| `multiplier` | `float` | Optionnel (`1.5`) | Facteur multiplicateur par retry. | **Câblé** |
| `max_wait_sec` | `float` | Optionnel (`60.0`) | Plafond du délai d'attente. | **Câblé** |
| `jitter_min` / `jitter_max` | `float` | Optionnel (`0.7` / `1.3`) | Gigue aléatoire appliquée au backoff. | **Câblé** |
| `retryable_codes` | `frozenset[int]` | Optionnel (`{408, 429, 500, 502, 503, 504}`) | Codes HTTP retentables. | **Câblé** |
| `switch_cred_codes` | `frozenset[int]` | Optionnel (`{401, 403}`) | Codes déclenchant une rotation immédiate d'identifiant. | **Câblé** |
| `rotate_cred_on_429` | `bool` | Optionnel (`False`) | Si `True`, bascule de credential sur `429` après épuisement des retries. | **Câblé** |
| `mirror_urls` | `tuple[str, ...]` | Optionnel (`()`) | URLs miroirs alternatives (verrous `lock_endpoint_url` / Auto-Heal `unlock_endpoint_url` sur HTTP 200). | **Câblé** |
| `endpoint_lock_min` | `int` | Optionnel (`5`) | Durée de mise en quarantaine d'un miroir (`engine_kv` préfixe `endpoint_lock:`). | **Câblé** |

---

## 3. Recette pas-à-pas

### Étape 1 — Créer `constants.py`
Définir `ENGINE_ID`, `MODELS`, `DEFAULT_ROLE_MODELS` et `ENGINE_SPEC = EngineSpec(...)`. Respecter `VALID_ENGINE_ID_RE`. Vérifier que chaque clé de `default_role_models` pointe vers une clé présente dans `models`, et que chaque modèle possède les rôles cohérents.

### Étape 2 — Créer `auth.py` *(si `auth_schema` non `None`)*
Lire les credentials chiffrés AEAD exclusivement dans `identity.db::engine_credentials` via :
```python
from echo_state_manager import EchoStateManager

rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials(ENGINE_ID)
creds = rec.get("credentials") if (rec and rec.get("enabled", True)) else None
```
Répartition normative (vérifiée par `ci/audit_kiss_ssot.py`) :
- **`auth.py`** : stockage/lecture AEAD exclusif dans `identity.db::engine_credentials`, validation distante et provisioning/onboarding du compte fournisseur (ex. `fetch_google_user_info`, `provision_google_account`).
- **`oauth_flow.py`** *(si `pkce_ssh` ou flux interactif)* : orchestration éphémère **en mémoire uniquement** (zéro transit SQLite), consommant directement les primitives mutualisées `echo_ssh_tunnel.py` et `echo_pkce_server.py`, puis persistance AEAD directe et rafraîchissement de quota best-effort.
- **`quota.py`** *(si jauge/crédits)* : lecture/rafraîchissement des quotas utilisant `engines.helpers.format_quota_reset_time`.
- **`driver.py`** : façade moteur ≤ `550` LOC (`MAX_LOC_ENGINE_FILE`).

Ne jamais stocker de secret en clair ou de jeton de rafraîchissement (`oauth_refresh_token`) dans `engine_kv` (`engine_kv` sert aux états opérationnels : caches quota, curseurs, verrous `endpoint_lock:{idx}`). **Interdictions absolues** : recréer `echo_auth.py`, importer `echo_auth`, utiliser la table obsolète `identity.db::auth_data` (supprimée en Schéma v5 par `14-owui-libs/migrations/013_drop_legacy_auth_data.py`), ou commiter tout littéral secret synthétique (`AIza...`, `GOCSPX-...`, `ya29....`) dans un `.py` versionné (construire les fausses clés de test dynamiquement au runtime). Pour la canonisation des bases existantes : migrations idempotentes `012_canonicalize_engine_credentials.py` puis `013_drop_legacy_auth_data.py` (`dry_run=True` par défaut, roundtrip AEAD vérifié avant `DROP TABLE auth_data` et `PRAGMA user_version = 5`).

### Étape 3 — Créer `driver.py`
Hériter de `BaseEngine` (ou de `_gemini_shared.GeminiBaseEngine` pour les moteurs Gemini, qui factorise `_resolve_model_spec`, `_resolve_dynamic_effective_model_spec`, `transcribe_stt` Zéro-RAM, les 7 hooks `*_continuity` et `format_response_schema`) et implémenter uniquement les méthodes correspondant aux rôles déclarés :

> **Helpers mutualisés (`base.py` / `BaseEngine`)** : `parse_positive_int(raw)` (parsing entier strictement positif), `convert_declarations_to_openai_tools(raw_tools)` (conversion `functionDeclarations` → `tools=[{type:'function', function:...}]`), `BaseEngine._resolve_db(users_root)` (isolation `EngineDbStore` pour tests) et `BaseEngine.get_quota_snapshot()` natif lorsque `quota_mode == "usage_ledger"` (inutile de les redéfinir dans les pilotes `usage_ledger`).

> **Contrat d'entrée agnostique (`payload` & kwargs normalisés)** : `call()` et `stream()` reçoivent un `payload` agnostique **sans `generationConfig` Gemini** (`contents`, `systemInstruction`, `tools`, `toolConfig`, `safetySettings`). `EchoEngineRouter._prepare_dispatch()` transmet les kwargs normalisés suivants (filtrés automatiquement via `_filter_callable_kwargs` selon la signature de chaque pilote) : `requested_thinking`, `thinking_policy`, `turn_boost`, `is_fallback`, `include_thoughts`, `requested_max_output`, `response_schema`, `is_json`, `service_tier`, `resolved_model_spec`, `cred_user_id`, `cred_users_root`.

| Rôle | Méthodes à implémenter | Contrat de sortie |
| :--- | :--- | :--- |
| `ROLE_CHAT` | `call(...)`, `stream(...)` | `dict` / `AsyncIterator[dict]` au format ECHO/Gemini (`candidates[0].content.parts`, `usageMetadata`). |
| `ROLE_DISTILL` | `call(...)` | Doit retourner `candidates[0].content.parts` (hors `thought=True`), lu directement par `dispatch_distillation` (`helpers.py:219-225`). |
| `ROLE_STT` | `transcribe_stt(audio_bytes, mime_type, prompt, user_id, ...)` | `str` (transcription brute). Utiliser `register_memory_stream` / `release_memory_stream` en `try/finally` pour le Zéro-RAM. |
| `ROLE_TTS` | `list_tts_voices()`, `synthesize_tts(text, voice=..., speed=..., pitch=...)` (et `ModelSpec.tts: TtsCapabilitiesSpec`) | `list[dict[str, Any]]` normalisé `{id, name, locale, gender, multilingual}` trié par `sort_tts_voices()` (multilingues puis langues ECHO puis autres, féminines en premier) / `AsyncIterator[bytes]` ou `TtsAudioStream` (`synthesize_tts_stream()` propageant `media_type`). Les paramètres `voice`/`speed`/`pitch` sont déclarés via `ModelSpec.tts` (et **non** dans `custom_options`) et exposés dans `Paramètres → Audio` via `GET /echo/v1/audio/tts/capabilities`. |
| `ROLE_IMAGE_GEN` | `generate_image(...)` | **Non déclarée sur `BaseEngine`** et non implémentée dans les moteurs actuels (appelée par `getattr`). |
| Auth `BaseEngine` | `has_active_credentials`, `get_auth_status`, `validate_credentials -> tuple[bool, str]`, `save_credentials`, `delete_credentials`, `start_auth_flow`, `cancel_auth_flow` | Contrat universel consommé par la façade pure `llm_auth.py` (et `echo_ui.py` pour la jauge). `validate_credentials()` retourne `(ok, message)`. |
| Quotas & Miroirs | `get_quota_snapshot(user_id, ...)`, `get_cached_quota_snapshot(user_id, ...)` | `resolve_engine_gauge_snapshot_sync()` lit le cache de façon agnostique ; utiliser `EngineDbStore.unlock_endpoint_url()` en Auto-Heal sur HTTP 200. |

**Conventions obligatoires dans `driver.py`** :
1. **Concurrence** : encadrer tout appel réseau par `async with self.scheduler.slot(user_id, self.spec, lane=lane):`.
2. **Résilience** : utiliser `EngineResilienceRunner` (`decide_http_error`, `decide_timeout`). En streaming, passer `is_committed=bool(is_committed()) if callable(is_committed) else has_output`. Ne jamais retenter une fois une sortie irréversible émise. Appeler `on_retry()` après `asyncio.sleep(wait_sec)`.
3. **Comptabilisation (`usage_ledger`)** : si `quota_mode="usage_ledger"` et `uses_user_db=True`, appeler `db.record_usage(user_id, model_spec.id, UsageReport(...), model_spec.pricing)` dans `call()` et dans le `finally:` de `stream()`.
4. **Exceptions contractuelles** :
   - `ValueError` : modèle inconnu.
   - `RuntimeError` : credentials manquants / dépendance optionnelle absente.
   - `FatalAPIError` (`from echo_http import FatalAPIError`) : erreur HTTP 400 non récupérable (stoppe immédiatement `call_cascade`).
   - `httpx.TimeoutException` : propagée si `runner.decide_timeout(...)` retourne `"abort"`.
   - `validate_credentials()` : retourne un tuple `(bool, str)` (`(True, "")` si valide, `(False, "raison")` sinon) — ou lève une exception (`ValueError` / `RuntimeError`) en cas d'erreur de validation. `save_credentials()` propage les erreurs en HTTP 400.
5. **Hooks de continuité** : les 7 méthodes de `BaseEngine` sont déjà No-Op. Les surcharger uniquement si votre fournisseur impose des jetons opaques à isoler dans `chats/{cid}/engine-<id>.db` (`turn_continuity`, `call_continuity`, `thread_continuity`).
6. **Schéma de réponse structurée (`format_response_schema`)** : méthode polymorphique sur `BaseEngine` appelée automatiquement par `EchoEngineRouter._prepare_dispatch()` dès que `response_schema` est non `None`. Par défaut, elle délègue à `unwrap_response_schema(schema)` (JSON Schema standard déplié, sans `$ref`/`$defs`). Surcharger uniquement si le fournisseur impose son propre dialecte (ex. types OpenAPI 3.0 en majuscules sur Gemini via `normalize_response_schema`, ou `additionalProperties: false` sur objets via `format_openai_response_schema`).

> **Note `db_root_dir` / `users_root`** : `EchoEngineRouter._prepare_dispatch` transmet `chat_id`, `options`, `users_root` si la signature de votre méthode les accepte (filtrage via `_filter_callable_kwargs`). Instancier `EngineDbStore(self.spec, users_root=users_root) if users_root else self.db` garantit l'isolation des tests unitaires.

### Étape 4 — Créer `__init__.py`
Exporter `ENGINE_SPEC` et `ENGINE_CLASS`.

### Étape 5 — Ajouter les clés i18n (6 langues obligatoires)
Pour chaque `AuthFieldSpec.label_i18n`, `OptionSpec.label_i18n`, `OptionSpec.description_i18n` et `OptionSpec.low_value_warning_i18n`, ajouter la clé **plate** (pas d'objet JSON imbriqué) dans les 6 fichiers :
- `14-owui-libs/locales/fr.json` (source)
- `en.json`, `es.json`, `de.json`, `it.json`, `pt.json`

Format existant (`fr.json:1076-1078`) :
```json
"echo.engines.mon_moteur.api_key": "Clé API",
"echo.engines.mon_moteur.base_url": "URL de base de l'API"
```

### Étape 6 — Mettre à jour les tests/audits figés & valider
Deux garde-fous figent actuellement la liste exacte des 6 moteurs embarqués :
1. `ci/audit_kiss_ssot.py` (`assert ids == ['gemini-aistudio', 'gemini-codeassist', 'gemini-vertex', 'microsoft-edgetts', 'ollama-client', 'openai-compat']`) et son bloc AST d'isolation inter-moteurs.
2. `ci/no_regress_tests/test_engines_abstraction.py` (`expected_ids = {"gemini-codeassist", "gemini-aistudio", "gemini-vertex", "microsoft-edgetts", "ollama-client", "openai-compat"}`).

Commandes de validation en `.venv` :
```powershell
.venv\Scripts\python.exe ci\audit_kiss_ssot.py
.venv\Scripts\python.exe -m unittest discover -s ci/no_regress_tests -p "test_engines_abstraction.py" -v
.venv\Scripts\python.exe -m unittest discover -s ci/no_regress_tests -p "test_ui_multi_engine.py" -v
.venv\Scripts\python.exe -m unittest discover -s ci/no_regress_tests -p "test_i18n_parity.py" -v
```

---

## 4. Exemples complets

### Exemple A — Moteur minimal sans auth ni base SQLite (`ROLE_TTS`)

Calqué directement sur [`microsoft_edgetts/`](./microsoft_edgetts/).

**`14-owui-libs/engines/my_tts/constants.py`**
```python
# -*- coding: utf-8 -*-
from ..specs import ROLE_TTS, ConcurrencySpec, EngineSpec, ModelSpec, ResilienceSpec
from ..tts_specs import TtsCapabilitiesSpec, TtsRangeSpec, TtsVoiceSpec

ENGINE_ID = "my-tts"

MY_TTS_VOICES: tuple[TtsVoiceSpec, ...] = (
    TtsVoiceSpec("fr-default", "Claire", "fr-FR", "female", False),
    TtsVoiceSpec("en-default", "Ava", "en-US", "female", True),
)

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="My TTS",
    short_name="My TTS",
    roles=frozenset({ROLE_TTS}),
    models={
        "my-tts-v1": ModelSpec(
            id="my-tts-v1",
            label="My TTS v1",
            roles=frozenset({ROLE_TTS}),
            max_input_tokens=None,
            max_output_tokens=None,
            default_utility_output_tokens=None,
            thinking=None,
            modalities=frozenset({"text", "audio_out"}),
            role_params={"default_voice": "en-default", "output_mime": "audio/mpeg"},
            tts=TtsCapabilitiesSpec(
                output_mime="audio/mpeg",
                supports_voice=True,
                voice_mode="enum",
                default_voice="en-default",
                speed=TtsRangeSpec(0.5, 2.0, 0.05, 1.0, "x"),
                pitch=TtsRangeSpec(-50, 50, 1, -2, "Hz"),
                supports_voice_refresh=True,
                voice_cache_ttl_default_sec=21600,
                voice_cache_ttl_choices_sec=(3600, 21600, 43200, 86400, 604800, 0),
            ),
        ),
    },
    default_role_models={"MODEL_PEITHO": "my-tts-v1"},
    auth_schema=None,
    concurrency=ConcurrencySpec(mode="parallel", max_inflight=4),
    resilience=ResilienceSpec(max_retries=2, base_delay_sec=1.0, multiplier=1.5, max_wait_sec=10.0),
    uses_user_db=False,
    uses_session_db=False,
    quota_mode="unmetered",
)
```

**`14-owui-libs/engines/my_tts/driver.py`**
```python
# -*- coding: utf-8 -*-
from typing import Any, AsyncIterator, Optional

from ..base import BaseEngine
from ..specs import EngineSpec
from ..tts_specs import sort_tts_voices
from .constants import ENGINE_SPEC, MY_TTS_VOICES


class MyTtsEngine(BaseEngine):
    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    async def list_tts_voices(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return sort_tts_voices(MY_TTS_VOICES)

    async def synthesize_tts(
        self,
        text: str,
        voice: Optional[str] = None,
        speed: float = 1.0,
        pitch: str = "0Hz",
    ) -> AsyncIterator[bytes]:
        _ = (voice, speed, pitch)
        clean = str(text or "").strip()
        if not clean:
            return
        # Remplacer par l'appel asynchrone au SDK/service TTS
        yield b""

    async def get_quota_snapshot(self, *args: Any, **kwargs: Any) -> dict[str, str]:
        return {"quota_type": "UNMETERED"}
```

**`14-owui-libs/engines/my_tts/__init__.py`**
```python
# -*- coding: utf-8 -*-
from .constants import ENGINE_ID, ENGINE_SPEC
from .driver import MyTtsEngine

ENGINE_CLASS = MyTtsEngine
__all__ = ["ENGINE_CLASS", "ENGINE_ID", "ENGINE_SPEC", "MyTtsEngine"]
```

---

### Exemple B — Squelette générique API REST LLM (`endpoint_bearer` + `usage_ledger` + résilience)

Patron neutre pour tout fournisseur REST HTTP (Bearer token, `serial_pipe` ou `parallel`, comptabilisation SQLite, streaming SSE avec garde `is_committed`).

> **UI modulaire multi-champs** : `SecretFieldsAuth.svelte` consomme directement `auth.fields[key]` renvoyé par `get_auth_status()`, et `DELETE /engines/{id}/credentials?field_key=...` cible chaque champ sans helper hardcodé. Pour un flux d'auth personnalisé hors `pkce_ssh`/`secret_slots`/`endpoint_bearer`, enregistrer un composant dédié dans `Settings/llm_auth/registry.ts` (`ENGINE_AUTH_OVERRIDES`).

**`14-owui-libs/engines/custom_rest_llm/constants.py`**
```python
# -*- coding: utf-8 -*-
from ..specs import (
    ROLE_CHAT,
    ROLE_DISTILL,
    AuthFieldSpec,
    AuthSchemaSpec,
    ConcurrencySpec,
    EngineSpec,
    ModelSpec,
    OptionSpec,
    PricingSpec,
    ResilienceSpec,
)

ENGINE_ID = "custom-rest-llm"
DEFAULT_BASE_URL = "https://api.example.com/v1"

MODELS: dict[str, ModelSpec] = {
    "custom-large": ModelSpec(
        id="custom-large",
        label="Custom Large",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=128_000,
        max_output_tokens=16_384,
        modalities=frozenset({"text"}),
        pricing=PricingSpec(input_per_1m_usd=2.0, cached_per_1m_usd=0.5, output_per_1m_usd=8.0),
    ),
    "custom-fast": ModelSpec(
        id="custom-fast",
        label="Custom Fast",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=128_000,
        max_output_tokens=8_192,
        modalities=frozenset({"text"}),
        pricing=PricingSpec(input_per_1m_usd=0.2, cached_per_1m_usd=0.05, output_per_1m_usd=0.8),
    ),
}

DEFAULT_ROLE_MODELS: dict[str, str] = {
    "MODEL_ATHENA": "custom-large",
    "MODEL_PROMETHEUS": "custom-large",
    "MODEL_APOLLO": "custom-fast",
    "MODEL_ZEPHYR": "custom-fast",
    "MODEL_DIONYSOS": "custom-fast",
}

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="Custom REST LLM",
    short_name="Custom REST",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    auth_schema=AuthSchemaSpec(
        mode="endpoint_bearer",
        fields=(
            AuthFieldSpec(key="api_key", label_i18n="echo.engines.custom_rest.api_key", secret=True, required=True),
        ),
    ),
    concurrency=ConcurrencySpec(mode="serial_pipe", max_inflight=1, min_spacing_ms=100),
    resilience=ResilienceSpec(max_retries=3, base_delay_sec=2.0, multiplier=1.5, max_wait_sec=30.0),
    custom_options=(
        OptionSpec(key="strict_mode", label_i18n="echo.engines.custom_rest.strict_mode", kind="bool", default=False),
    ),
    uses_user_db=True,
    uses_session_db=False,
    quota_mode="usage_ledger",
)
```

**`14-owui-libs/engines/custom_rest_llm/auth.py`**
```python
# -*- coding: utf-8 -*-
from typing import Any, Optional

from .constants import DEFAULT_BASE_URL, ENGINE_ID


def resolve_bearer_credentials(
    user_id: str,
    credentials: Optional[dict[str, Any]] = None,
    users_root: Optional[str] = None,
) -> tuple[str, str]:
    """Retourne (base_url, api_key) depuis credentials explicites ou identity.db."""
    if isinstance(credentials, dict) and credentials.get("api_key"):
        return str(credentials.get("base_url") or DEFAULT_BASE_URL).rstrip("/"), str(credentials["api_key"]).strip()
    if not user_id:
        return DEFAULT_BASE_URL, ""
    from echo_state_manager import EchoStateManager

    rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials(ENGINE_ID)
    if rec and rec.get("enabled", True) and isinstance(creds := rec.get("credentials"), dict):
        key = str(creds.get("api_key") or "").strip()
        url = str(creds.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        return url, key
    return DEFAULT_BASE_URL, ""
```

**`14-owui-libs/engines/custom_rest_llm/driver.py`**
```python
# -*- coding: utf-8 -*-
import asyncio
from typing import Any, AsyncIterator, Callable, Optional

import httpx

from echo_constants import build_httpx_timeout
from echo_http import FatalAPIError, _get_global_client

from ..base import BaseEngine
from ..runtime import EngineResilienceRunner
from ..specs import EngineSpec, LANE_SUBAGENT, ModelSpec, UsageReport
from .auth import resolve_bearer_credentials
from .constants import ENGINE_SPEC


class CustomRestLlmEngine(BaseEngine):
    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    def _resolve_model_spec(self, target_model: str) -> ModelSpec:
        mapped = self.spec.default_role_models.get(target_model, target_model)
        spec = self.spec.models.get(mapped)
        if spec is None:
            raise ValueError(f"Modèle inconnu pour {self.spec.engine_id} : {target_model!r}")
        return spec

    def _to_provider_body(self, model_spec: ModelSpec, payload: dict[str, Any], options: Optional[dict[str, Any]]) -> dict[str, Any]:
        # À adapter au format du fournisseur cible
        _ = options
        return {"model": model_spec.id, "contents": payload.get("contents", [])}

    def _to_echo_response(self, raw: dict[str, Any]) -> tuple[dict[str, Any], UsageReport]:
        text = str(raw.get("text") or "")
        u = raw.get("usage") or {}
        usage = UsageReport(
            uncached_input=int(u.get("input_tokens") or 0),
            cached_input=int(u.get("cached_tokens") or 0),
            output_text=int(u.get("output_tokens") or 0),
        )
        return (
            {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]},
            usage,
        )

    async def call(
        self,
        target_model: str,
        payload: dict[str, Any],
        user_id: str,
        *,
        credentials: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT,
        timeout: float = 120.0,
        options: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None,
        turn_boost: bool = False,
        is_fallback: bool = False,
        include_thoughts: bool = False,
        requested_max_output: Optional[int] = None,
        response_schema: Any = None,
        is_json: bool = False,
        service_tier: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        _ = (
            requested_thinking, thinking_policy, turn_boost, is_fallback, include_thoughts,
            requested_max_output, response_schema, is_json, service_tier,
        )
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        model_spec = resolved_model_spec or self._resolve_model_spec(target_model)
        base_url, api_key = resolve_bearer_credentials(eff_cred_uid, credentials=credentials, users_root=eff_cred_root)
        if not api_key:
            raise RuntimeError(f"Clé API manquante pour {self.spec.engine_id}.")

        db = self._resolve_db(users_root)
        runner = EngineResilienceRunner(resilience=self.spec.resilience, service_tiers=self.spec.service_tiers)
        client = http_client or await _get_global_client()
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        body = self._to_provider_body(model_spec, payload, options)

        async with self.scheduler.slot(user_id, self.spec, lane=lane):
            while True:
                try:
                    resp = await client.post(f"{base_url}/generate", json=body, headers=headers, timeout=build_httpx_timeout(timeout))
                except httpx.TimeoutException:
                    action, wait_sec = runner.decide_timeout()
                    if action == "abort":
                        raise
                    if wait_sec > 0.0:
                        await asyncio.sleep(wait_sec)
                    continue

                if resp.status_code == 200:
                    echo_data, usage = self._to_echo_response(resp.json())
                    db.record_usage(user_id, model_spec.id, usage, model_spec.pricing)
                    return echo_data
                if resp.status_code == 400:
                    raise FatalAPIError(f"Erreur 400 {self.spec.engine_id}: {resp.text}")
                action, wait_sec = runner.decide_http_error(resp.status_code)
                if action == "abort":
                    resp.raise_for_status()
                if wait_sec > 0.0:
                    await asyncio.sleep(wait_sec)

    async def stream(
        self,
        target_model: str,
        payload: dict[str, Any],
        user_id: str,
        *,
        credentials: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT,
        timeout: float = 180.0,
        options: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None,
        turn_boost: bool = False,
        is_fallback: bool = False,
        include_thoughts: bool = False,
        requested_max_output: Optional[int] = None,
        response_schema: Any = None,
        is_json: bool = False,
        service_tier: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
        is_committed: Optional[Callable[[], bool]] = None,
        on_retry: Optional[Callable[[], None]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None,
    ) -> AsyncIterator[dict[str, Any]]:
        _ = (
            requested_thinking, thinking_policy, turn_boost, is_fallback, include_thoughts,
            requested_max_output, response_schema, is_json, service_tier,
        )
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        model_spec = resolved_model_spec or self._resolve_model_spec(target_model)
        base_url, api_key = resolve_bearer_credentials(eff_cred_uid, credentials=credentials, users_root=eff_cred_root)
        if not api_key:
            raise RuntimeError(f"Clé API manquante pour {self.spec.engine_id}.")

        db = self._resolve_db(users_root)
        runner = EngineResilienceRunner(resilience=self.spec.resilience, service_tiers=self.spec.service_tiers)
        client = http_client or await _get_global_client()
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        body = {**self._to_provider_body(model_spec, payload, options), "stream": True}
        has_output = False
        last_usage: Optional[UsageReport] = None

        async with self.scheduler.slot(user_id, self.spec, lane=lane):
            try:
                while True:
                    should_retry, wait_sec = False, 0.0
                    try:
                        async with client.stream("POST", f"{base_url}/generate", json=body, headers=headers, timeout=build_httpx_timeout(timeout)) as resp:
                            if resp.status_code != 200:
                                err = (await resp.aread()).decode("utf-8", errors="replace")
                                if resp.status_code == 400:
                                    raise FatalAPIError(f"Erreur 400 {self.spec.engine_id}: {err}")
                                committed = bool(is_committed()) if callable(is_committed) else has_output
                                action, wait_sec = runner.decide_http_error(resp.status_code, is_committed=committed)
                                if action == "abort":
                                    resp.raise_for_status()
                                should_retry = True
                            else:
                                async for line in resp.aiter_lines():
                                    if not line or not line.startswith("data:"):
                                        continue
                                    chunk = line[5:].strip()
                                    if chunk == "[DONE]":
                                        break
                                    has_output = True
                                    yield {"candidates": [{"content": {"role": "model", "parts": [{"text": chunk}]}}]}
                                return
                    except httpx.TimeoutException:
                        committed = bool(is_committed()) if callable(is_committed) else has_output
                        action, wait_sec = runner.decide_timeout(is_committed=committed)
                        if action == "abort":
                            raise
                        should_retry = True
                    if should_retry:
                        if wait_sec > 0.0:
                            await asyncio.sleep(wait_sec)
                        if callable(on_retry):
                            on_retry()
                        continue
            finally:
                if last_usage is not None:
                    db.record_usage(user_id, model_spec.id, last_usage, model_spec.pricing)

    async def validate_credentials(self, credentials: dict[str, Any]) -> tuple[bool, str]:
        key = str(credentials.get("api_key") or "").strip()
        if not key:
            return False, "Clé API vide."
        return True, ""
```

**`14-owui-libs/engines/custom_rest_llm/__init__.py`**
```python
# -*- coding: utf-8 -*-
from .constants import ENGINE_ID, ENGINE_SPEC
from .driver import CustomRestLlmEngine

ENGINE_CLASS = CustomRestLlmEngine
__all__ = ["ENGINE_CLASS", "ENGINE_ID", "ENGINE_SPEC", "CustomRestLlmEngine"]
```

---

### Exemple C — Adaptateur concret OpenAI-compatible (`/v1/chat/completions`)

Spécialisation concrète de l'Exemple B permettant de brancher OpenAI, vLLM, Ollama (`/v1`), OpenRouter, DeepSeek ou Mistral tout en renvoyant le contrat ECHO (`candidates[0].content.parts`).

**`14-owui-libs/engines/openai_compat/constants.py`**
```python
# -*- coding: utf-8 -*-
from ..specs import (
    ROLE_CHAT,
    ROLE_DISTILL,
    AuthFieldSpec,
    AuthSchemaSpec,
    ConcurrencySpec,
    EngineSpec,
    ModelSpec,
    PricingSpec,
    ResilienceSpec,
    ThinkingSpec,
)

ENGINE_ID = "openai-compat"
OPENAI_BASE_URL = "https://api.openai.com/v1"

MODELS: dict[str, ModelSpec] = {
    "gpt-5": ModelSpec(
        id="gpt-5",
        label="GPT-5",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=400_000,
        max_output_tokens=128_000,
        thinking=ThinkingSpec(
            mode="effort",
            mapping={"low": "low", "medium": "medium", "high": "high"},
            default_level="medium",
            streams_thoughts=False,
        ),
        pricing=PricingSpec(input_per_1m_usd=1.25, cached_per_1m_usd=0.125, output_per_1m_usd=10.0),
    ),
    "gpt-5-mini": ModelSpec(
        id="gpt-5-mini",
        label="GPT-5 Mini",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=400_000,
        max_output_tokens=65_536,
        thinking=ThinkingSpec(
            mode="effort",
            mapping={"minimal": "minimal", "low": "low", "medium": "medium", "high": "high"},
            default_level="low",
            streams_thoughts=False,
        ),
        pricing=PricingSpec(input_per_1m_usd=0.25, cached_per_1m_usd=0.025, output_per_1m_usd=2.0),
    ),
}

DEFAULT_ROLE_MODELS: dict[str, str] = {
    "MODEL_ATHENA": "gpt-5",
    "MODEL_PROMETHEUS": "gpt-5",
    "MODEL_APOLLO": "gpt-5-mini",
    "MODEL_ZEPHYR": "gpt-5-mini",
    "MODEL_DIONYSOS": "gpt-5-mini",
}

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="OpenAI Compatible",
    short_name="Compat OpenAI",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    auth_schema=AuthSchemaSpec(
        mode="secret_slots",
        fields=(
            AuthFieldSpec(key="api_key", label_i18n="echo.engines.openai_compat.api_key", secret=True, required=True),
        ),
    ),
    concurrency=ConcurrencySpec(mode="parallel", max_inflight=4),
    resilience=ResilienceSpec(max_retries=3, base_delay_sec=2.0, multiplier=1.5, max_wait_sec=60.0),
    uses_user_db=True,
    uses_session_db=False,
    quota_mode="usage_ledger",
)
```

**Traduction `payload` ECHO ⇄ `/v1/chat/completions` (`driver.py` — fonctions pures de codec)**
```python
# -*- coding: utf-8 -*-
import orjson
from typing import Any, Optional

from ..base import convert_declarations_to_openai_tools
from ..specs import ModelSpec, UsageReport


def echo_payload_to_openai_body(
    model_spec: ModelSpec,
    payload: dict[str, Any],
    *,
    stream: bool = False,
    requested_thinking: Optional[str] = None,
    thinking_policy: Optional[str] = None,
    turn_boost: bool = False,
    is_fallback: bool = False,
    include_thoughts: bool = False,
    is_json: bool = False,
) -> dict[str, Any]:
    _ = include_thoughts
    messages: list[dict[str, Any]] = []

    sys_inst = payload.get("systemInstruction") or {}
    sys_parts = [str(p.get("text") or "") for p in (sys_inst.get("parts") or []) if isinstance(p, dict) and p.get("text")]
    if sys_parts:
        messages.append({"role": "system", "content": "\n".join(sys_parts)})

    for turn in (payload.get("contents") or []):
        role = "assistant" if turn.get("role") == "model" else "user"
        text_chunks: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for part in (turn.get("parts") or []):
            if not isinstance(part, dict):
                continue
            if part.get("thought"):
                continue
            if "text" in part:
                text_chunks.append(str(part["text"]))
            elif "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append({
                    "id": fc.get("id") or fc.get("name", "call"),
                    "type": "function",
                    "function": {"name": fc["name"], "arguments": orjson.dumps(fc.get("args") or {}).decode("utf-8")},
                })
            elif "functionResponse" in part:
                fr = part["functionResponse"]
                messages.append({
                    "role": "tool",
                    "tool_call_id": fr.get("id") or fr.get("name", "call"),
                    "content": orjson.dumps(fr.get("response") or {}).decode("utf-8"),
                })
        if text_chunks or tool_calls:
            msg: dict[str, Any] = {"role": role, "content": "\n".join(text_chunks) if text_chunks else None}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            messages.append(msg)

    body: dict[str, Any] = {"model": model_spec.id, "messages": messages, "stream": stream}
    tools = convert_declarations_to_openai_tools(payload.get("tools"))
    if tools:
        body["tools"] = tools
    if model_spec.max_output_tokens is not None:
        body["max_completion_tokens"] = model_spec.max_output_tokens
    if stream:
        body["stream_options"] = {"include_usage": True}
    if is_json:
        body["response_format"] = {"type": "json_object"}
    if model_spec.thinking is not None:
        eff_level = model_spec.thinking.choose_effective_level(
            requested_level=requested_thinking,
            policy=thinking_policy,
            boost=turn_boost,
            is_fallback_cascade=is_fallback,
        )
        if eff_level is not None:
            body["reasoning_effort"] = eff_level
    return body


def openai_response_to_echo(raw: dict[str, Any]) -> tuple[dict[str, Any], UsageReport]:
    choices = raw.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices else {}
    parts: list[dict[str, Any]] = []
    if msg.get("content"):
        parts.append({"text": str(msg["content"])})
    for tc in (msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        parsed_args = orjson.loads(raw_args) if isinstance(raw_args, str) else raw_args
        parts.append({"functionCall": {"id": tc.get("id"), "name": fn.get("name", ""), "args": parsed_args}})

    u = raw.get("usage") or {}
    prompt_details = u.get("prompt_tokens_details") or {}
    comp_details = u.get("completion_tokens_details") or {}
    cached = int(prompt_details.get("cached_tokens") or 0)
    reasoning = int(comp_details.get("reasoning_tokens") or 0)
    total_prompt = int(u.get("prompt_tokens") or 0)
    total_comp = int(u.get("completion_tokens") or 0)

    usage = UsageReport(
        uncached_input=max(0, total_prompt - cached),
        cached_input=cached,
        output_text=max(0, total_comp - reasoning),
        output_reasoning=reasoning,
    )
    return (
        {
            "candidates": [{"content": {"role": "model", "parts": parts}}],
            "usageMetadata": usage.to_legacy_gemini_usage(),
        },
        usage,
    )
```

> **Point de vigilance sur le streaming OpenAI** : les arguments de `delta.tool_calls` arrivent fragmentés sur plusieurs trames SSE (`function.arguments` concaténés par `index`). Les accumuler dans un buffer avant d'émettre un `functionCall` complet évite de casser le parseur d'outils. Pour `call()` / `stream()` / `get_quota_snapshot()` / `validate_credentials()`, reprendre exactement la structure de l'Exemple B en ciblant `f"{OPENAI_BASE_URL}/chat/completions"` (et `GET {OPENAI_BASE_URL}/models` pour `validate_credentials`).

---

## 5. Points de vigilance actuels du code

| Sujet | Constat vérifié | Impact pratique |
| :--- | :--- | :--- |
| Validation `AuthFieldSpec` | `pattern` est vérifié JS côté client et `required` est affiché/propagé dans `SecretFieldsAuth.svelte`. | Revalider les formats et champs obligatoires dans `validate_credentials()` (retour `(False, "raison")` ou exception). |
| `custom_options` & `service_tiers` UI | Rendus dynamiquement via `SchemaOptionsForm.svelte` (`scope="engine"` sur `EngineCard.svelte`, `scope="model"` filtré par `roles` sur `PantheonBindingsTable.svelte`). | `OptionSpec` supporte `min_value`/`max_value`/`step`, `description_i18n`, `choice_labels` et `low_value_warning_*`. |
| `dispatch_distillation` | `helpers.py:219-225` parse `candidates[0].content.parts` (hors `thought=True`). | Tout moteur `ROLE_DISTILL` doit retourner cette structure ECHO. |
| `generate_image` | Absente de `BaseEngine` ; implémentée optionnellement via `.media` sur `ollama-client` et `openai-compat` (`getattr`). | Déclarer la méthode directement sur votre pilote si vous exposez `ROLE_IMAGE_GEN`. |
| `resolve_effective_model_spec` & `ENGINE_OPTIONS:<id>` | Les options utilisateur des moteurs chat sont stockées sous `ENGINE_OPTIONS:<engine_id>` (`ENGINE_OPTIONS_KEY_PREFIX`) avec rétrocompatibilité `CHAT_ENGINE.options`. `BaseEngine.resolve_effective_model_spec()` applique le plafond `context_window` (`0` = auto, minimum `8192`), le plafond `max_output_tokens` (`0` = auto, minimum `256`), le clamp de `options["thinking_level"]` via `ThinkingSpec._clamp_to_supported()` et le paramètre `output_detected_is_authoritative` (ex. `False` sur `openai-compat`, clamp par `cached_ctx` GGUF sur `ollama-client`). | Surcharger cette méthode (comme `ollama-client` et `openai-compat` via `engine_kv["model_meta:<tag>"]`, ou `_gemini_shared.GeminiBaseEngine` via `maybe_strip_gemini_thinking`) pour **toujours** appliquer l'état thinking persisté en `engine_kv` — `router.can_boost_thinking()` et `resolve_effective_thinking_label()` consomment ce résultat. |
| Surcharges admin runtime | `default_thinking_level` est appliqué dans `helpers.py` (`apply_admin_overrides_to_model_spec` et `apply_admin_overrides_to_engine_dict`). La surcharge `pricing` reste ignorée au profit de `models.dev`. | Ne pas compter sur la surcharge admin `pricing` pour modifier le tarif de `record_usage()`. |
| Fallback `chat_eid` | `engines/__init__.py` résout `default_chat_engine` puis privilégie `gemini-codeassist` et le premier moteur chat actif ayant des credentials. | Un nouveau moteur chat doit être explicitement sélectionné par l'utilisateur (ou configuré). |
| Surcharge UI d'auth par moteur | `Settings/llm_auth/registry.ts` fournit `ENGINE_AUTH_OVERRIDES` (prioritaire sur `AUTH_MODE_COMPONENTS`). | Enregistrer ici un composant Svelte dédié uniquement si aucun des 3 modes génériques (`pkce_ssh`, `secret_slots`, `endpoint_bearer`) ne convient. |

*(Note architecture : `MAX_LOC_ENGINE_FILE = 550` lignes est appliqué par `audit_kiss_ssot.py` sur tous les fichiers de `14-owui-libs/engines/` ; le Schéma v5 et les migrations `011`, `012_canonicalize_engine_credentials.py` et `013_drop_legacy_auth_data.py` assurent le passage vers `identity.db::engine_credentials`, la suppression définitive d'`echo_auth.py` et de `identity.db::auth_data`, ainsi que l'absence de `oauth_refresh_token` dans `engine_kv` et de tout littéral secret synthétique dans les `.py` versionnés.)*

---

## 6. Checklist finale avant merge

- [ ] `engine_id` valide `^[a-z0-9][a-z0-9_-]{1,48}$`.
- [ ] Tous les nouveaux fichiers du package font `<= 550` lignes.
- [ ] Aucun import croisé vers un autre moteur (ni `_gemini_shared` si non-Gemini).
- [ ] `__init__.py` expose `ENGINE_SPEC` (`EngineSpec`) et `ENGINE_CLASS` (sous-classe de `BaseEngine`).
- [ ] `spec.to_public_dict()` est sérialisable en JSON sans perte.
- [ ] Clés `echo.engines.<id>.*` ajoutées dans les 6 fichiers `14-owui-libs/locales/{fr,en,es,de,it,pt}.json` (et `provider_name` défini si `mode="pkce_ssh"`).
- [ ] Si `uses_session_db=True` : `COMMIT` sur `engine-<id>.db` précède `session.db`.
- [ ] Contrat auth `BaseEngine` implémenté (`has_active_credentials`, `get_auth_status`, `validate_credentials -> tuple[bool, str]`, `save_credentials`, `delete_credentials`, et `start_auth_flow`/`cancel_auth_flow` si flux OAuth).
- [ ] `ci/audit_kiss_ssot.py` et `ci/no_regress_tests/test_engines_abstraction.py` mis à jour si le moteur est intégré au dépôt.
- [ ] `HOWTO.md` mis à jour si le contrat `specs.py` / `BaseEngine` ou le câblage UI a évolué.
- [ ] `audit_kiss_ssot.py`, `test_engines_abstraction.py`, `test_ui_multi_engine.py` et `test_i18n_parity.py` passent au vert en `.venv`.
