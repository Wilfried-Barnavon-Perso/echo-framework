# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
Suite de tests hors-production pour le Lot 6 — Frontend SvelteKit Multi-Moteurs Schema-Driven.
version: 6.69.15.1

# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# - 6.69.15.1 : Contrats PantheonBindingsTable (thinking in dynMeta, reset thinking_level au changement de modèle, isolation héritage adminSlot.params et libellé Auto explicite).
# - 6.63.3.1 : Contrats multi-instances UI (EnginePublicSpec, wrappers API user/admin, EchoAdminModels, LlmAuth, EngineCard) et callbacks credentials unifiés.
# - 6.61.3.2 : Contrats EngineCard (accordéon, header-actions), tri alphabétique moteurs/slots, filtrage o.roles, getSlotDisplayName, ordre llm_auth/audio et Audio voice_moved_hint.
# - 6.61.3.1 : Mise à jour contrats UI Panthéon v2 (SchemaOptionsForm, PantheonBindingsTable, EngineCard isAdminScope, jauge temps réel, zéro littéral moteur).
# - 6.55.0.1 : Mise à jour de VALID_TABS pour intégrer l'onglet observability (Cortex & Audit) dans Settings.svelte.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
WEBUI_SRC = REPO_ROOT / "16-docker-echo-webui" / "src"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from echo_constants import ECHO_LOGICAL_MODELS  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import EchoEngineRouter, list_engine_specs  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class TestLot6TypeScriptApiContracts(unittest.TestCase):
    """Axe 1 : Contrats API TypeScript Schema-Driven (llm_auth.ts, models_admin.ts)."""

    def test_llm_auth_ts_schema_driven_types_and_endpoints(self) -> None:
        src = (WEBUI_SRC / "lib" / "apis" / "echo" / "llm_auth.ts").read_text(encoding="utf-8")
        for sym in (
            "export type EngineRole",
            "export type QuotaMode",
            "export interface EngineThinkingPublicSpec",
            "export interface EnginePricingPublicSpec",
            "export interface EngineModelPublicSpec",
            "export interface EngineAuthFieldPublicSpec",
            "export interface EngineAuthSchemaPublicSpec",
            "provider_name?: string;",
            "export interface EngineOptionPublicSpec",
            "export interface EngineServiceTierPublicSpec",
            "export interface EngineConcurrencyPublicSpec",
            "export interface EnginePublicSpec",
            "effective_role_models?: Record<string, string>;",
            "export interface EngineAuthStatusInfo",
            "fields?: Record<string, EngineAuthFieldState>;",
            "export interface EngineUsageLedgerTotals",
            "export interface EngineQuotaInfo",
            "export interface EngineStatusItem",
            "export interface LogicalModelPublicSpec",
            "export interface ModelBindingEntry",
            "export const saveEngineCredentials",
            "export const deleteEngineCredentials",
            "?field_key=${encodeURIComponent(fieldKey)}",
            "export const startEngineOAuthFlow",
            "export const cancelEngineOAuthFlow",
            "export const discoverUserEngineModels",
            "export const saveUserBindings",
            "export const saveUserModelBindings",
            "max_instances?: number;",
            "base_engine_id?: string;",
            "is_instance?: boolean;",
            "can_add_instance?: boolean;",
            "createUserEngineInstance",
            "renameUserEngineInstance",
            "deleteUserEngineInstance",
            "requestCreateEngineInstance",
        ):
            self.assertIn(sym, src)

        for legacy_shim in (
            "startLlmOAuthFlow",
            "cancelLlmOAuthFlow",
            "saveLlmApiKey",
            "deleteLlmApiKey",
        ):
            self.assertNotIn(legacy_shim, src)

        for mode in ("'secret_slots'", "'pkce_ssh'", "'endpoint_bearer'"):
            self.assertIn(mode, src)

        for endpoint in (
            "/llm-auth/engines/${encodeURIComponent(engineId)}/credentials",
            "/llm-auth/engines/${encodeURIComponent(engineId)}/oauth/start",
            "/llm-auth/engines/${encodeURIComponent(engineId)}/oauth/cancel",
            "/llm-auth/bindings",
        ):
            self.assertIn(endpoint, src)

    def test_models_admin_ts_contract(self) -> None:
        src = (WEBUI_SRC / "lib" / "apis" / "echo" / "models_admin.ts").read_text(encoding="utf-8")
        for sym in (
            "export type PantheonMode",
            "export interface PantheonSlotConfig",
            "export interface AdminModelsConfigV2",
            "export interface LogicalModelMeta",
            "export interface DiscoveredModel",
            "export interface AdminModelOverrideEntry",
            "export interface AdminModelsConfig",
            "export interface AdminModelsResponse",
            "export const getAdminModelsConfig",
            "export const saveAdminModelsConfig",
            "export const putAdminEngineCredentials",
            "export const deleteAdminEngineCredentials",
            "export const startAdminEngineOauth",
            "export const cancelAdminEngineOauth",
            "export const discoverAdminEngineModels",
            "'/admin/models'",
            "engine_instances?:",
            "createAdminEngineInstance",
            "renameAdminEngineInstance",
            "deleteAdminEngineInstance",
        ):
            self.assertIn(sym, src)


class TestLot6Stores(unittest.TestCase):
    """Axe 2 : Stores ECHO (ECHO_COGNITIVE_MODELS intact, ECHO_PANTHEON_MODELS, catalogue)."""

    def test_echo_stores_contracts(self) -> None:
        src = (WEBUI_SRC / "lib" / "stores" / "echo" / "index.ts").read_text(encoding="utf-8")
        for sym in (
            "export const ECHO_COGNITIVE_MODELS",
            "export const ECHO_PANTHEON_MODELS",
            "export const echoLlmCatalog",
            "export const echoLlmCatalogVersion",
            "export const echoEffectiveBindings",
            "export const bumpEchoLlmCatalogVersion",
            "export const echoChatSealedEngines",
            "export const invalidateEchoLlmCatalog",
            "export const refreshEchoLlmCatalog",
            "engine_id?: string;",
            "engine_label?: string;",
            "quota_mode?:",
            "quota_payload?:",
        ):
            self.assertIn(sym, src)

        cog_match = re.search(r"export const ECHO_COGNITIVE_MODELS[\s\S]*?\n\};", src)
        self.assertIsNotNone(cog_match)
        cog_block = cog_match.group(0)
        for k in ("MODEL_ZEPHYR", "MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA"):
            self.assertIn(k, cog_block)
        for k in ("MODEL_DIONYSOS", "MODEL_HERMES", "MODEL_PEITHO", "MODEL_HEPHAESTUS"):
            self.assertNotIn(k, cog_block)
            self.assertIn(k, src)

    def test_pantheon_roles_ssot_consistency(self) -> None:
        src = (WEBUI_SRC / "lib" / "stores" / "echo" / "index.ts").read_text(encoding="utf-8")
        pantheon_match = re.search(r"export const ECHO_PANTHEON_MODELS[\s\S]*?\n\};", src)
        self.assertIsNotNone(pantheon_match)
        pantheon_block = pantheon_match.group(0)
        for slot_key, expected_role in (
            ("MODEL_DIONYSOS", "distill"),
            ("MODEL_HEPHAESTUS", "image_gen"),
        ):
            self.assertEqual(ECHO_LOGICAL_MODELS[slot_key]["role"], expected_role)
            slot_match = re.search(rf"{slot_key}:\s*\{{([\s\S]*?)\}}", pantheon_block)
            self.assertIsNotNone(slot_match, f"{slot_key} absent de ECHO_PANTHEON_MODELS")
            self.assertIn(f"role: '{expected_role}'", slot_match.group(1))


class TestLot6AdminModelsPage(unittest.TestCase):
    """Axe 3 : Administration Schema-Driven /admin/settings/models."""

    def test_admin_settings_mounts_models_tab(self) -> None:
        src = (WEBUI_SRC / "lib" / "components" / "admin" / "Settings.svelte").read_text(
            encoding="utf-8"
        )
        self.assertIn("EchoAdminModels", src)
        self.assertIn("const VALID_TABS = ['general', 'interface', 'models', 'observability'] as const;", src)
        self.assertIn('href="/admin/settings/models"', src)

    def test_echo_admin_models_svelte_features(self) -> None:
        src = (
            WEBUI_SRC / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte"
        ).read_text(encoding="utf-8")
        for token in (
            "getAdminModelsConfig",
            "saveAdminModelsConfig",
            "putAdminEngineCredentials",
            "deleteAdminEngineCredentials",
            "startAdminEngineOauth",
            "cancelAdminEngineOauth",
            "discoverAdminEngineModels",
            "EngineCard",
            "isAdminScope={true}",
            "PantheonBindingsTable",
            'scope="admin"',
            "enabled_engines",
            "engine_options",
            "pantheon",
            "version: 2",
            "echo.admin_models.min_one_chat_engine",
            "echo.admin_models.pantheon_governance_title",
            "invalidateEchoLlmCatalog",
            "echo.llm_auth.credentials_saved",
            "echo.llm_auth.credentials_deleted",
            ".sort((a, b) => (a.label || a.engine_id).localeCompare(b.label || b.engine_id))",
            "createAdminEngineInstance",
            "renameAdminEngineInstance",
            "deleteAdminEngineInstance",
            "ConfirmDialog",
            "canManageInstances",
            "eng.base_engine_id || eng.engine_id",
        ):
            self.assertIn(token, src)
        for obsolete in (
            "defaultBindings",
            "default_bindings",
            "model_overrides",
            "engine_role_models",
            "echo.llm_auth.api_key_saved",
            "echo.llm_auth.api_key_deleted",
            "onSaveField={() => {}}",
            "onDeleteField={() => {}}",
        ):
            self.assertNotIn(obsolete, src)

        tab_icon_src = (
            WEBUI_SRC / "lib" / "components" / "admin" / "Settings" / "AdminTabIcon.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("AiChip", tab_icon_src)
        self.assertTrue((WEBUI_SRC / "lib" / "components" / "icons" / "AiChip.svelte").is_file())


class TestLot6UserSettings(unittest.TestCase):
    """Axe 4 : Réglages utilisateur (LlmAuth, Audio, SettingsModal)."""

    def test_llm_auth_svelte_schema_driven(self) -> None:
        settings_dir = WEBUI_SRC / "lib" / "components" / "chat" / "Settings"
        llm_auth_dir = settings_dir / "llm_auth"
        src = (settings_dir / "LlmAuth.svelte").read_text(encoding="utf-8")
        for token in (
            "EngineCard",
            "isAdminScope={false}",
            "PantheonBindingsTable",
            'scope="user"',
            "saveEngineCredentials",
            "deleteEngineCredentials",
            "startEngineOAuthFlow",
            "cancelEngineOAuthFlow",
            "discoverUserEngineModels",
            "saveUserBindings",
            "pantheon_overrides",
            "engineOptions",
            "onChangeEngineOptions",
            "refreshEchoLlmCatalog",
            "echoLlmCatalog.set",
            "refreshGaugeSnapshot",
            "echo.llm_auth.credentials_saved",
            "echo.llm_auth.credentials_deleted",
            "{#if governanceMode !== 'forced'}",
            "(a.label || a.engine_id).localeCompare(b.label || b.engine_id)",
            "createUserEngineInstance",
            "renameUserEngineInstance",
            "deleteUserEngineInstance",
            "canManageInstances",
            "onSaveCredentials",
            "onDeleteCredentials",
        ):
            self.assertIn(token, src)
        for removed in (
            "resolveSlotForField",
            "echo.llm_auth.api_key_saved",
            "echo.llm_auth.api_key_deleted",
        ):
            self.assertNotIn(removed, src)
        danger_idx = src.index("echo.llm_auth.danger_section_title")
        guard_idx = src.rindex("{#if governanceMode !== 'forced'}", 0, danger_idx)
        self.assertLess(guard_idx, danger_idx)

        schema_form_src = (llm_auth_dir / "SchemaOptionsForm.svelte").read_text(encoding="utf-8")
        for token in (
            "export let scope: 'engine' | 'model';",
            "export let slotRole: string = '';",
            "low_value_warning_i18n",
            "choice_labels",
            "description_i18n",
        ):
            self.assertIn(token, schema_form_src)
        self.assertNotIn("opt.key === 'context_window'", schema_form_src)
        self.assertNotIn("opt.key !== 'context_window'", schema_form_src)

        pantheon_src = (llm_auth_dir / "PantheonBindingsTable.svelte").read_text(encoding="utf-8")
        for token in (
            "SchemaOptionsForm",
            "model_selection_mode",
            "dynamic_freeform",
            "datalist",
            "onDiscoverModels",
            "getSelectedModelMeta",
            "getInheritedModelId",
            "getFreeformSuggestions",
            "is_template",
            "model_default_placeholder",
            "model_inherited_placeholder",
            "templateMeta",
            "autoDiscoveredKeys",
            "echo.pantheon.managed_by_admin",
            "echo.pantheon.user_auth_required",
            "echo.pantheon.forced_missing_admin_auth",
            ".sort((a, b) => (a.label || a.engine_id).localeCompare(b.label || b.engine_id))",
            "o.roles",
            "(!o.roles || o.roles.length === 0 || o.roles.includes(slot.role))",
            ".sort((a, b) => (a.hierarchy ?? 99) - (b.hierarchy ?? 99))",
            "getSlotDisplayName",
            "getSlotDisplayName(a, $i18n.t).localeCompare(getSlotDisplayName(b, $i18n.t))",
            "tier.trim().toLowerCase()",
            "formatModality",
            "echo.engines.modalities.",
            "inheritAdminParams",
            "delete nextParams.thinking_level",
            "'thinking' in dynMeta ? dynMeta.thinking : templateMeta.thinking",
            "hasDistinctUserModel",
            "k === 'thinking_level' || k === 'context_window' || k === 'max_output_tokens'",
            "modelChanged",
            "modelMeta?.thinking?.default_level || 'auto'",
            "_196px",
            "_112px",
        ):
            self.assertIn(token, pantheon_src)
        self.assertNotIn("_auto]", pantheon_src)

        registry_src = (llm_auth_dir / "registry.ts").read_text(encoding="utf-8")
        for token in (
            "ENGINE_AUTH_OVERRIDES",
            "resolveAuthComponent",
            "pkce_ssh",
            "oauth2_pkce",
            "secret_slots",
            "endpoint_bearer",
        ):
            self.assertIn(token, registry_src)

        card_src = (llm_auth_dir / "EngineCard.svelte").read_text(encoding="utf-8")
        for token in (
            "resolveAuthComponent",
            "EngineQuotaPanel",
            "SchemaOptionsForm",
            "isAdminScope",
            "aria-expanded={expanded}",
            "let expanded = defaultExpanded;",
            '<slot name="header-actions" />',
            "auth_configured",
            "canManageInstances",
            "onCreateInstance",
            "onRenameInstance",
            "onDeleteInstance",
            "echo.llm_auth.add_instance_button",
            "echo.llm_auth.delete_instance_button",
            'maxlength="48"',
        ):
            self.assertIn(token, card_src)

        secret_src = (llm_auth_dir / "SecretFieldsAuth.svelte").read_text(encoding="utf-8")
        for token in (
            "auth_schema",
            "fields",
            "field.required",
            "aria-required",
            "endpoint_bearer",
            "onSaveAllFields",
            "isGroupedMode",
        ):
            self.assertIn(token, secret_src)
        self.assertNotIn("resolveSlotForField", secret_src)
        self.assertNotIn("\trequired={field.required", secret_src)
        self.assertNotIn(" required={field.required", secret_src)
        admin_models_src = (
            WEBUI_SRC / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("novalidate", admin_models_src)

        pkce_src = (llm_auth_dir / "PkceSshAuth.svelte").read_text(encoding="utf-8")
        self.assertIn("provider_name", pkce_src)
        for token in (
            "SecretFieldsAuth",
            "hasAuthFields",
            "requiredFieldsReady",
            "oauth_fields_required",
        ):
            self.assertIn(token, pkce_src)
        for forbidden_key in (
            "connect_google",
            "reconnect_google",
            "no_google_account",
            "authorize_google",
            "open_google_auth",
        ):
            self.assertNotIn(forbidden_key, pkce_src)

        quota_src = (llm_auth_dir / "EngineQuotaPanel.svelte").read_text(encoding="utf-8")
        for token in ("quota_mode", "windows_5h_weekly", "usage_ledger", "unmetered"):
            self.assertIn(token, quota_src)

    def test_zero_engine_id_literals_in_llm_ui(self) -> None:
        settings_dir = WEBUI_SRC / "lib" / "components" / "chat" / "Settings"
        llm_auth_dir = settings_dir / "llm_auth"
        targets = [
            WEBUI_SRC / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte",
            settings_dir / "LlmAuth.svelte",
            *sorted(p for p in llm_auth_dir.rglob("*") if p.is_file() and p.suffix in {".svelte", ".ts"}),
        ]
        forbidden = (
            "gemini-codeassist",
            "gemini-aistudio",
            "gemini-vertex",
            "ollama-client",
            "openai-compat",
            "microsoft-edgetts",
        )
        for tf in targets:
            content = tf.read_text(encoding="utf-8")
            for lit in forbidden:
                self.assertNotIn(lit, content, f"Littéral moteur interdit '{lit}' dans {tf}")

    def test_audio_and_settings_modal(self) -> None:
        audio_src = (
            WEBUI_SRC / "lib" / "components" / "chat" / "Settings" / "Audio.svelte"
        ).read_text(encoding="utf-8")
        self.assertNotIn('datalist id="voice-list"', audio_src)
        self.assertIn("getEchoTtsCapabilities", audio_src)
        self.assertIn("echo-tts-voice-options", audio_src)
        self.assertIn("echo.audio.tts_voice_label", audio_src)
        self.assertIn("echo.audio.voice_group_multilingual", audio_src)
        self.assertIn("echo.audio.gender_female", audio_src)
        self.assertIn("echo.audio.voice_moved_hint", audio_src)
        self.assertIn("supports_voice_refresh", audio_src)
        self.assertIn("voice_cache_ttl_choices_sec", audio_src)
        self.assertIn("ArrowPath", audio_src)
        self.assertIn("MAX_PREVIEW_CHARS = 300", audio_src)
        self.assertIn("togglePreview", audio_src)
        self.assertIn("stopPreview", audio_src)
        self.assertIn("onDestroy", audio_src)
        self.assertIn("MODEL_HERMES", audio_src)
        self.assertIn("MODEL_PEITHO", audio_src)
        self.assertIn("m.role === 'stt'", audio_src)
        self.assertIn("m.role === 'tts'", audio_src)
        self.assertNotIn("'MODEL_ZEPHYR'", audio_src)
        for lit in ("microsoft-edgetts", "ollama-client", "openai-compat", "gemini-codeassist", "gemini-aistudio", "gemini-vertex"):
            self.assertNotIn(lit, audio_src)

        modal_src = (
            WEBUI_SRC / "lib" / "components" / "chat" / "SettingsModal.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("'echo.engines.'", modal_src)
        self.assertIn("'echo.pantheon.'", modal_src)
        self.assertIn("AiChip", modal_src)
        self.assertNotIn("LockClosed", modal_src)
        self.assertIn("llm_auth: $i18n.t('Preferences')", modal_src)
        self.assertLess(modal_src.index("id: 'llm_auth'"), modal_src.index("id: 'audio'"))
        self.assertLess(
            modal_src.index("llm_auth: $i18n.t('Preferences')"),
            modal_src.index("audio: $i18n.t('Preferences')"),
        )


class TestLot6ModelSelectorAndGauge(unittest.TestCase):
    """Axes 5 & 6 : ModelSelector.svelte et EchoContextGauge.svelte."""

    def test_model_selector_engine_picker_and_seal(self) -> None:
        src = (WEBUI_SRC / "lib" / "components" / "chat" / "ModelSelector.svelte").read_text(
            encoding="utf-8"
        )
        for token in (
            "selectedModels = ['echo_orchestrator']",
            "export let isBlankChat: boolean | undefined = undefined;",
            "echoActiveModel",
            "getEchoModelBadge",
            "Écho",
        ):
            self.assertIn(token, src)
        for removed in (
            "echo-engine-selector-pill",
            "showEnginePopover",
            "saveUserModelBindings",
            "echoChatSealedEngines",
            "echo.model_selector.engine_sealed_tooltip",
        ):
            self.assertNotIn(removed, src)

    def test_echo_context_gauge_polymorphic_modes(self) -> None:
        src = (
            WEBUI_SRC / "lib" / "components" / "echo" / "EchoContextGauge.svelte"
        ).read_text(encoding="utf-8")
        for token in (
            "windows_5h_weekly",
            "usage_ledger",
            "unmetered",
            "engineLabel",
            "quotaPayload",
            "echo.gauge.ledger_section",
            "echo.gauge.quota_unmetered",
            "echoActiveModel",
            "echoEffectiveBindings",
            "echoLlmCatalogVersion",
            "clientMaxInputTokens",
        ):
            self.assertIn(token, src)


class TestLot6SealingLifecycleIntegration(unittest.TestCase):
    """Axe 7 : Cycle de vie scellement session (UUID standard et chat temporaire local:<uuid>)."""

    def _run_sealing_cycle(self, chat_id_1: str, chat_id_2: str) -> None:
        admin_cfg = {
            "enabled_engines": ["gemini-aistudio", "gemini-codeassist", "microsoft-edgetts"],
            "model_overrides": {},
            "default_bindings": {},
        }
        router = EchoEngineRouter()
        with tempfile.TemporaryDirectory() as tmpdir:
            uid = "user_lot6_test"
            user_mgr = EchoStateManager(user_id=uid, db_root_dir=tmpdir)
            user_mgr.save_user_model_bindings_bulk({"CHAT_ENGINE": {"engine_id": "gemini-aistudio"}})

            eng1, _, _ = router.resolve_binding(
                uid, "MODEL_ZEPHYR", chat_id=chat_id_1, admin_config_override=admin_cfg, users_root=tmpdir
            )
            self.assertEqual(eng1.spec.engine_id, "gemini-aistudio")

            sess1 = EchoStateManager(user_id=uid, chat_id=chat_id_1, db_root_dir=tmpdir)
            sealed = sess1.set_session_engine_id("gemini-aistudio", only_if_unset=True)
            self.assertEqual(sealed, "gemini-aistudio")

            user_mgr.save_user_model_bindings_bulk({"CHAT_ENGINE": {"engine_id": "gemini-codeassist"}})

            eng1_after, _, _ = router.resolve_binding(
                uid, "MODEL_ZEPHYR", chat_id=chat_id_1, admin_config_override=admin_cfg, users_root=tmpdir
            )
            self.assertEqual(eng1_after.spec.engine_id, "gemini-aistudio")

            eng2_new, _, _ = router.resolve_binding(
                uid, "MODEL_ZEPHYR", chat_id=chat_id_2, admin_config_override=admin_cfg, users_root=tmpdir
            )
            self.assertEqual(eng2_new.spec.engine_id, "gemini-codeassist")

    def test_standard_uuid_chat_sealing_lifecycle(self) -> None:
        self._run_sealing_cycle(
            "11111111-2222-3333-4444-555555555555",
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        )

    def test_temporary_local_chat_sealing_lifecycle(self) -> None:
        self._run_sealing_cycle(
            "local:11111111-2222-3333-4444-555555555555",
            "local:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        )


class TestLot6EngineSpecsI18nParity(unittest.TestCase):
    """Axe 8 : Parité 6 langues de tous les label_i18n exposés par list_engine_specs()."""

    def test_all_engine_spec_label_i18n_present_in_all_locales(self) -> None:
        keys: set[str] = set()
        for spec in list_engine_specs():
            if spec.auth_schema:
                for fld in spec.auth_schema.fields:
                    keys.add(fld.label_i18n)
            for opt in spec.custom_options:
                keys.add(opt.label_i18n)

        self.assertGreater(len(keys), 0)
        lot2_keys = {
            "echo.llm_auth.title",
            "echo.pipe.auth_required",
            "echo.llm_auth.oauth_connect_provider",
            "echo.llm_auth.oauth_reconnect_provider",
            "echo.llm_auth.oauth_no_account_provider",
            "echo.llm_auth.oauth_authorize_provider",
            "echo.llm_auth.oauth_open_provider",
            "echo.llm_auth.oauth_connect_generic",
            "echo.llm_auth.oauth_reconnect_generic",
            "echo.llm_auth.oauth_no_account_generic",
            "echo.llm_auth.oauth_authorize_generic",
            "echo.llm_auth.oauth_open_generic",
            "echo.admin_models.tab_title",
            "echo.audio.gender_female",
            "echo.audio.gender_male",
            "echo.audio.gender_neutral",
            "echo.audio.tts_pitch_description",
            "echo.audio.tts_pitch_label",
            "echo.audio.tts_preview_default_text",
            "echo.audio.tts_preview_description",
            "echo.audio.tts_preview_error",
            "echo.audio.tts_preview_label",
            "echo.audio.tts_preview_play",
            "echo.audio.tts_preview_stop",
            "echo.audio.tts_voice_cache_ttl_days",
            "echo.audio.tts_voice_cache_ttl_description",
            "echo.audio.tts_voice_cache_ttl_hours",
            "echo.audio.tts_voice_cache_ttl_label",
            "echo.audio.tts_voice_cache_ttl_manual",
            "echo.audio.tts_voice_description",
            "echo.audio.tts_voice_label",
            "echo.audio.tts_voice_loading",
            "echo.audio.tts_voice_refresh",
            "echo.audio.tts_voice_refresh_fallback",
            "echo.audio.tts_voice_search_placeholder",
            "echo.audio.tts_voice_unavailable",
            "echo.audio.voice_group_multilingual",
            "echo.audio.voice_group_other",
            "echo.audio.voice_moved_hint",
        }
        all_keys = keys | lot2_keys
        for lang in ("fr", "en", "es", "de", "it", "pt"):
            catalog = json.loads((LIBS_DIR / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
            for key in all_keys:
                self.assertIn(key, catalog, f"{key} manquant dans {lang}.json")
                self.assertTrue(str(catalog[key]).strip(), f"{key} vide dans {lang}.json")

        fr_catalog = json.loads((LIBS_DIR / "locales" / "fr.json").read_text(encoding="utf-8"))
        self.assertEqual(fr_catalog["echo.llm_auth.title"], "Modèles IA")
        self.assertIn("Modèles IA", fr_catalog["echo.pipe.auth_required"])

    def test_gemini_codeassist_model_labels_cleaned(self) -> None:
        from engines.gemini_codeassist.constants import MODELS as CA_MODELS

        self.assertEqual(CA_MODELS["gemini-4-carbon-high"].label, "Gemini 4 Carbon")
        self.assertEqual(CA_MODELS["gemini-4-neon-medium"].label, "Gemini 4 Neon")
        self.assertEqual(CA_MODELS["gemini-helium-high"].label, "Gemini Helium")


if __name__ == "__main__":
    unittest.main()
