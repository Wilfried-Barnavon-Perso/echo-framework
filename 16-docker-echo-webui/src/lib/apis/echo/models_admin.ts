// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.63.3.1
import { get } from 'svelte/store';
import { echoRequestJson } from '$lib/apis/echo';
import i18n from '$lib/i18n';
import {
	requestCreateEngineInstance,
	requestDeleteEngineInstance,
	requestRenameEngineInstance,
	type ApiKeySlot,
	type EngineInstanceCreateResponse,
	type EngineInstanceDeleteResponse,
	type EngineInstanceMetadata,
	type EngineInstanceRenameResponse,
	type EngineOptionPublicSpec,
	type EnginePricingPublicSpec,
	type EnginePublicSpec,
	type EngineStatusItem,
	type LogicalModelPublicSpec,
	type ModelBindingEntry,
	type OAuthStartResponse,
	type PkceFlowState
} from './llm_auth';

export type {
	EngineInstanceCreateResponse,
	EngineInstanceDeleteResponse,
	EngineInstanceMetadata,
	EngineInstanceRenameResponse
} from './llm_auth';

export type PantheonMode = 'per_user' | 'forced';

export interface PantheonSlotConfig {
	mode: PantheonMode;
	engine_id: string;
	model_id: string;
	params: Record<string, any>;
}

export interface EngineOptionSpec extends EngineOptionPublicSpec {
	scope?: 'engine' | 'model';
	description?: string;
	roles?: string[];
	min?: number;
	max?: number;
	step?: number;
}

export interface LogicalModelMeta extends LogicalModelPublicSpec {
	label: string;
	label_i18n?: string;
	icon?: string;
	optional: boolean;
	recommended_min_context: number | null;
}

export interface DiscoveredModel {
	id: string;
	label?: string;
	roles?: string[];
	context_window?: number | null;
	max_input_tokens?: number | null;
	max_output_tokens?: number | null;
	thinking?: Record<string, any> | null;
	thinking_levels?: string[];
	allowed_thinking_levels?: string[];
	modalities?: string[];
	service_tiers?: string[];
	allowed_service_tiers?: string[];
	[key: string]: any;
}

export interface DiscoverModelsResponse {
	ok?: boolean;
	engine_id: string;
	role?: string | null;
	model_selection_mode?: string;
	models: DiscoveredModel[];
}

export interface AdminModelOverrideEntry {
	label?: string;
	enabled?: boolean;
	max_input_tokens?: number | null;
	max_output_tokens?: number | null;
	default_thinking_level?: string | null;
	pricing?: Partial<EnginePricingPublicSpec> | null;
}

export interface AdminModelsConfig {
	version?: number;
	governance_mode?: PantheonMode;
	enabled_engines: string[];
	engine_options?: Record<string, Record<string, any>>;
	pantheon?: Record<string, PantheonSlotConfig>;
	model_overrides: Record<string, Record<string, AdminModelOverrideEntry>>;
	default_bindings: Record<string, ModelBindingEntry>;
	engine_role_models?: Record<string, Record<string, string>>;
	engine_instances?: Record<string, EngineInstanceMetadata>;
}

export interface AdminModelsConfigV2 {
	version: 2;
	governance_mode: PantheonMode;
	enabled_engines: string[];
	engine_options: Record<string, Record<string, any>>;
	pantheon: Record<string, PantheonSlotConfig>;
	model_overrides?: Record<string, Record<string, AdminModelOverrideEntry>>;
	default_bindings?: Record<string, ModelBindingEntry>;
	engine_role_models?: Record<string, Record<string, string>>;
	engine_instances?: Record<string, EngineInstanceMetadata>;
}

export interface AdminModelsResponse {
	status?: string;
	ok?: boolean;
	engines: (EnginePublicSpec & Partial<EngineStatusItem>)[];
	logical_models: (LogicalModelPublicSpec & Partial<LogicalModelMeta>)[];
	config: AdminModelsConfig;
	pkce_flow?: PkceFlowState;
}

export interface AdminEngineCredentialsPayload {
	credentials?: Record<string, any>;
	api_key?: string;
	slot?: ApiKeySlot;
	auth_mode?: string;
	validate_credentials?: boolean;
	enabled?: boolean;
}

export const getAdminModelsConfig = async (token: string): Promise<AdminModelsResponse> =>
	echoRequestJson<AdminModelsResponse>(
		'/admin/models',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.admin_models_load_error')
	);

export const saveAdminModelsConfig = async (
	token: string,
	payload: Partial<AdminModelsConfig | AdminModelsConfigV2>
): Promise<AdminModelsResponse> =>
	echoRequestJson<AdminModelsResponse>(
		'/admin/models',
		token,
		{
			method: 'PUT',
			body: JSON.stringify(payload)
		},
		get(i18n).t('echo.api.admin_models_save_error')
	);

export const putAdminEngineCredentials = async (
	token: string,
	engineId: string,
	payload: AdminEngineCredentialsPayload
): Promise<{ status: string; engine_id: string; auth: Record<string, any> }> =>
	echoRequestJson<{ status: string; engine_id: string; auth: Record<string, any> }>(
		`/admin/models/engines/${encodeURIComponent(engineId)}/credentials`,
		token,
		{
			method: 'PUT',
			body: JSON.stringify(payload)
		},
		get(i18n).t('echo.api.llm_auth_credentials_save_error')
	);

export const deleteAdminEngineCredentials = async (
	token: string,
	engineId: string,
	params?: { field_key?: string; slot?: ApiKeySlot | string }
): Promise<{ status: string; engine_id: string; slot?: string; auth?: Record<string, any> }> => {
	const qs = new URLSearchParams();
	if (params?.field_key) qs.set('field_key', params.field_key);
	if (params?.slot) qs.set('slot', params.slot);
	const query = qs.toString() ? `?${qs.toString()}` : '';
	return echoRequestJson<{ status: string; engine_id: string; slot?: string; auth?: Record<string, any> }>(
		`/admin/models/engines/${encodeURIComponent(engineId)}/credentials${query}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.llm_auth_credentials_delete_error')
	);
};

export const startAdminEngineOauth = async (
	token: string,
	engineId: string
): Promise<OAuthStartResponse> =>
	echoRequestJson<OAuthStartResponse>(
		`/admin/models/engines/${encodeURIComponent(engineId)}/oauth/start`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.llm_auth_oauth_start_error')
	);

export const cancelAdminEngineOauth = async (
	token: string,
	engineId: string
): Promise<{ status: string; engine_id: string }> =>
	echoRequestJson<{ status: string; engine_id: string }>(
		`/admin/models/engines/${encodeURIComponent(engineId)}/oauth/cancel`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.llm_auth_oauth_cancel_error')
	);

export const discoverAdminEngineModels = async (
	token: string,
	engineId: string,
	role?: string
): Promise<DiscoverModelsResponse> => {
	const qs = new URLSearchParams();
	if (role?.trim()) qs.set('role', role.trim());
	const query = qs.toString() ? `?${qs.toString()}` : '';
	return echoRequestJson<DiscoverModelsResponse>(
		`/admin/models/engines/${encodeURIComponent(engineId)}/models${query}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.admin_models_load_error')
	);
};

export const createAdminEngineInstance = (
	token: string,
	baseEngineId: string,
	displayName = ''
): Promise<EngineInstanceCreateResponse> =>
	requestCreateEngineInstance(token, '/admin/models', baseEngineId, displayName);

export const renameAdminEngineInstance = (
	token: string,
	engineId: string,
	displayName: string
): Promise<EngineInstanceRenameResponse> =>
	requestRenameEngineInstance(token, '/admin/models', engineId, displayName);

export const deleteAdminEngineInstance = (
	token: string,
	engineId: string
): Promise<EngineInstanceDeleteResponse> =>
	requestDeleteEngineInstance(token, '/admin/models', engineId);
