// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.67.1.1
// Historique: 6.67.1.1: Ajout action_url/action_label optionnels sur PkceFlowLastResult.
import { get } from 'svelte/store';
import { echoRequestJson } from '$lib/apis/echo';
import i18n from '$lib/i18n';

export type ApiKeySlot = 'primary' | 'secondary';

export interface PkceFlowLastResult {
	success: boolean;
	message: string;
	finished_at: number;
	action_url?: string | null;
	action_label?: string | null;
}

export interface PkceFlowState {
	engine_id?: string;
	active: boolean;
	ssh_command: string;
	temp_password: string;
	auth_url: string;
	server_ip: string;
	ssh_port: number;
	cb_port: number;
	expires_in_sec: number;
	ssh_tunnel_connected: boolean;
	last_result: PkceFlowLastResult | null;
}

export interface LlmQuotaSnapshot {
	auth_sources: string[];
	user_email: string | null;
	user_tier: string | null;
	project_id: string | null;
	tenant_id: string;
	credits_val: string;
	quota_fraction: number;
	quota_reset: string;
	quota_type: string;
	quota_model: string;
	quota_rpd_rem: string;
	quota_rpd_lim: string;
	quota_rpm_rem: string;
	quota_rpm_lim: string;
	quota_5h_fraction: number | null;
	quota_5h_reset: string;
	quota_5h_disabled: boolean;
	quota_weekly_fraction: number | null;
	quota_weekly_reset: string;
}

export type EngineRole = 'chat' | 'distill' | 'stt' | 'tts' | 'image_gen' | string;
export type QuotaMode = 'windows_5h_weekly' | 'usage_ledger' | 'unmetered';

export interface EngineThinkingPublicSpec {
	mode: 'levels' | 'budget' | 'effort';
	supported_levels: string[];
	mapping: Record<string, any>;
	default_level: string;
	streams_thoughts: boolean;
	can_auto_boost: boolean;
}

export interface EnginePricingPublicSpec {
	input_per_1m_usd: number;
	cached_per_1m_usd: number;
	output_per_1m_usd: number;
}

export interface EngineModelPublicSpec {
	id: string;
	label: string;
	enabled?: boolean;
	is_template?: boolean;
	roles: EngineRole[];
	max_input_tokens: number | null;
	max_output_tokens: number | null;
	default_utility_output_tokens: number | null;
	thinking: EngineThinkingPublicSpec | null;
	sampling_params: string[];
	modalities: string[];
	role_params: Record<string, any>;
	pricing: EnginePricingPublicSpec | null;
}

export interface EngineAuthFieldPublicSpec {
	key: string;
	label_i18n: string;
	secret: boolean;
	required: boolean;
	pattern: string | null;
	placeholder?: string | null;
}

export interface EngineAuthSchemaPublicSpec {
	mode: 'secret_slots' | 'pkce_ssh' | 'oauth2_pkce' | 'endpoint_bearer';
	fields: EngineAuthFieldPublicSpec[];
	provider_name?: string;
}

export interface EngineOptionPublicSpec {
	key: string;
	label_i18n: string;
	kind: 'bool' | 'enum' | 'int' | 'str';
	default: any;
	choices: string[];
	placeholder?: string | null;
	scope?: 'engine' | 'model';
	description?: string;
	roles?: string[];
	description_i18n?: string | null;
	choice_labels?: Record<string, string>;
	low_value_warning_i18n?: string | null;
	low_value_warning_roles?: string[];
	low_value_threshold?: number | null;
	min?: number;
	max?: number;
	step?: number;
}

export interface EngineServiceTierPublicSpec {
	tiers: string[];
	default_tier: string;
	auto_cascade: string[];
	wire_map: Record<string, string | null>;
	escalate_codes: number[];
}

export interface EngineConcurrencyPublicSpec {
	mode: 'serial_pipe' | 'parallel';
	max_inflight: number;
	min_spacing_ms: number;
}

export interface EnginePublicSpec {
	engine_id: string;
	label: string;
	enabled?: boolean;
	roles: EngineRole[];
	models: Record<string, EngineModelPublicSpec>;
	default_role_models: Record<string, string>;
	effective_role_models?: Record<string, string>;
	auth_schema: EngineAuthSchemaPublicSpec | null;
	concurrency: EngineConcurrencyPublicSpec;
	resilience: Record<string, any>;
	service_tiers: EngineServiceTierPublicSpec | null;
	custom_options: EngineOptionPublicSpec[];
	options?: EngineOptionPublicSpec[];
	model_selection_mode?: 'static' | 'dynamic_freeform' | string;
	uses_user_db: boolean;
	uses_session_db: boolean;
	quota_mode: QuotaMode;
	continuity_part_keys: string[];
	optional_role_options?: Record<string, string>;
	max_instances?: number;
	base_engine_id?: string;
	instance_index?: number;
	is_instance?: boolean;
	active_instances_count?: number;
	can_add_instance?: boolean;
	display_name?: string;
}

export interface EngineAuthFieldState {
	configured: boolean;
	masked?: string;
}

export interface EngineAuthStatusInfo {
	configured: boolean;
	auth_required: boolean;
	auth_mode?: string;
	oauth_connected?: boolean;
	user_email?: string;
	project_id?: string;
	user_tier?: string;
	primary_configured?: boolean;
	primary_masked?: string;
	secondary_configured?: boolean;
	secondary_masked?: string;
	fields?: Record<string, EngineAuthFieldState>;
	pkce_flow?: PkceFlowState;
	[key: string]: any;
}

export interface EngineUsageLedgerTotals {
	input_tokens?: number;
	cached_tokens?: number;
	output_tokens?: number;
	estimated_cost_usd?: number;
	requests_count?: number;
}

export interface EngineQuotaInfo {
	mode?: string;
	totals?: EngineUsageLedgerTotals;
	by_model?: Record<string, EngineUsageLedgerTotals>;
	[key: string]: any;
}

export interface EngineStatusItem extends EnginePublicSpec {
	auth: EngineAuthStatusInfo;
	quota: EngineQuotaInfo | LlmQuotaSnapshot | null;
}

export interface EngineInstanceMetadata {
	base_engine_id: string;
	instance_index: number;
	display_name: string;
}

export interface EngineInstanceCreateResponse {
	status: string;
	engine_id: string;
	instance: EngineInstanceMetadata;
	engine?: EngineStatusItem;
}

export interface EngineInstanceRenameResponse {
	status: string;
	engine_id: string;
	display_name: string;
	label: string;
}

export interface EngineInstanceDeleteResponse {
	status: string;
	engine_id: string;
}

export interface LogicalModelPublicSpec {
	key: string;
	role: EngineRole;
	label?: string;
	label_i18n?: string;
	icon?: string;
	hierarchy: number | null;
	conversational_pyramid: boolean;
	optional?: boolean;
	recommended_min_context?: number | null;
}

export interface PantheonAdminSlot {
	mode: 'per_user' | 'forced';
	engine_id: string;
	model_id: string;
	params: Record<string, any>;
}

export interface EffectiveBindingV2 {
	mode?: 'per_user' | 'forced';
	engine_id: string;
	model_id?: string;
	tech_model_id?: string;
	params?: Record<string, any>;
	options?: Record<string, any>;
	max_input_tokens?: number | null;
	max_output_tokens?: number | null;
	requires_user_auth?: boolean;
	configured?: boolean;
}

export interface ModelBindingEntry {
	engine_id: string;
	model_id?: string;
	tech_model_id?: string;
	params?: Record<string, any>;
	options?: Record<string, any>;
	reset?: boolean;
}

export interface UserBindingsPayloadV2 {
	engine_options?: Record<string, Record<string, any>>;
	pantheon_overrides?: Record<string, (Partial<ModelBindingEntry> & { reset?: boolean }) | null>;
	bindings?: Record<string, ModelBindingEntry | null>;
	chat_id?: string;
}

export interface LlmAuthStatusResponse {
	user_id: string;
	oauth_connected: boolean;
	snapshot: LlmQuotaSnapshot;
	api_keys: {
		primary_configured: boolean;
		primary_masked: string;
		secondary_configured: boolean;
		secondary_masked: string;
	};
	pkce_flow: PkceFlowState;
	engines?: EngineStatusItem[];
	logical_models?: LogicalModelPublicSpec[];
	governance_mode?: 'per_user' | 'forced';
	pantheon_admin?: Record<string, PantheonAdminSlot>;
	user_engine_options?: Record<string, Record<string, any>>;
	user_bindings?: Record<string, ModelBindingEntry>;
	user_model_bindings?: Record<string, ModelBindingEntry>;
	default_bindings?: Record<string, ModelBindingEntry>;
	effective_bindings?: Record<string, EffectiveBindingV2>;
	sealed_chat_engine_id?: string | null;
}

export type LlmAuthStatusV2 = LlmAuthStatusResponse;

export interface OAuthStartResponse {
	status: string;
	pkce_flow: PkceFlowState;
}

export const getLlmAuthStatus = async (
	token: string,
	refresh = false,
	chatId?: string
): Promise<LlmAuthStatusResponse> => {
	const params = new URLSearchParams();
	if (refresh) {
		params.set('refresh', 'true');
	}
	const cleanChatId = chatId?.trim();
	if (cleanChatId && cleanChatId !== '_new') {
		params.set('chat_id', cleanChatId);
	}
	const qs = params.toString();
	const query = qs ? `?${qs}` : '';
	return echoRequestJson<LlmAuthStatusResponse>(
		`/llm-auth/status${query}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.llm_auth_status_error')
	);
};

export const resetLlmAuth = async (
	token: string
): Promise<{ status: string; deleted: number }> =>
	echoRequestJson(
		'/llm-auth/reset',
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.llm_auth_reset_error')
	);

export const saveEngineCredentials = async (
	token: string,
	engineId: string,
	payload: {
		credentials?: Record<string, any>;
		api_key?: string;
		slot?: ApiKeySlot;
		auth_mode?: string;
	}
): Promise<{ status: string; engine_id: string; auth: Record<string, any> }> =>
	echoRequestJson<{ status: string; engine_id: string; auth: Record<string, any> }>(
		`/llm-auth/engines/${encodeURIComponent(engineId)}/credentials`,
		token,
		{
			method: 'PUT',
			body: JSON.stringify(payload)
		},
		get(i18n).t('echo.api.llm_auth_credentials_save_error')
	);

export const deleteEngineCredentials = async (
	token: string,
	engineId: string,
	fieldKey?: string
): Promise<{ status: string; engine_id: string; field_key?: string; auth?: Record<string, any> }> =>
	echoRequestJson<{ status: string; engine_id: string; field_key?: string; auth?: Record<string, any> }>(
		`/llm-auth/engines/${encodeURIComponent(engineId)}/credentials${fieldKey ? `?field_key=${encodeURIComponent(fieldKey)}` : ''}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.llm_auth_credentials_delete_error')
	);

export const startEngineOAuthFlow = async (
	token: string,
	engineId: string
): Promise<OAuthStartResponse> =>
	echoRequestJson<OAuthStartResponse>(
		`/llm-auth/engines/${encodeURIComponent(engineId)}/oauth/start`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.llm_auth_oauth_start_error')
	);

export const cancelEngineOAuthFlow = async (
	token: string,
	engineId: string
): Promise<{ status: string; engine_id: string }> =>
	echoRequestJson<{ status: string; engine_id: string }>(
		`/llm-auth/engines/${encodeURIComponent(engineId)}/oauth/cancel`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.llm_auth_oauth_cancel_error')
	);

export const discoverUserEngineModels = async (
	token: string,
	engineId: string,
	role?: string
): Promise<{
	ok?: boolean;
	engine_id: string;
	role?: string | null;
	model_selection_mode?: string;
	models: Array<{
		id: string;
		label?: string;
		roles?: string[];
		context_window?: number | null;
		max_input_tokens?: number | null;
		max_output_tokens?: number | null;
		[key: string]: any;
	}>;
}> => {
	const qs = new URLSearchParams();
	if (role?.trim()) qs.set('role', role.trim());
	const query = qs.toString() ? `?${qs.toString()}` : '';
	return echoRequestJson(
		`/llm-auth/engines/${encodeURIComponent(engineId)}/models${query}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.llm_auth_status_error')
	);
};

export const saveUserBindings = async (
	token: string,
	payload: UserBindingsPayloadV2
): Promise<{
	status: string;
	user_engine_options?: Record<string, Record<string, any>>;
	user_bindings?: Record<string, ModelBindingEntry>;
	user_model_bindings: Record<string, ModelBindingEntry>;
	effective_bindings: Record<string, EffectiveBindingV2>;
}> => {
	const cleanChatId = payload.chat_id?.trim();
	const body: Record<string, any> = {};
	if (payload.engine_options !== undefined) body.engine_options = payload.engine_options;
	if (payload.pantheon_overrides !== undefined) body.pantheon_overrides = payload.pantheon_overrides;
	if (payload.bindings !== undefined) body.bindings = payload.bindings;
	if (cleanChatId && cleanChatId !== '_new') body.chat_id = cleanChatId;
	return echoRequestJson<{
		status: string;
		user_engine_options?: Record<string, Record<string, any>>;
		user_bindings?: Record<string, ModelBindingEntry>;
		user_model_bindings: Record<string, ModelBindingEntry>;
		effective_bindings: Record<string, EffectiveBindingV2>;
	}>(
		'/llm-auth/bindings',
		token,
		{
			method: 'PUT',
			body: JSON.stringify(body)
		},
		get(i18n).t('echo.api.llm_auth_bindings_save_error')
	);
};

export const saveUserModelBindings = async (
	token: string,
	bindings: Record<string, ModelBindingEntry | null>,
	chatId?: string
): Promise<{
	status: string;
	user_engine_options?: Record<string, Record<string, any>>;
	user_bindings?: Record<string, ModelBindingEntry>;
	user_model_bindings: Record<string, ModelBindingEntry>;
	effective_bindings: Record<string, EffectiveBindingV2>;
}> => saveUserBindings(token, { bindings, chat_id: chatId });

export async function requestCreateEngineInstance(
	token: string,
	scopePrefix: '/llm-auth' | '/admin/models',
	baseEngineId: string,
	displayName = ''
): Promise<EngineInstanceCreateResponse> {
	return echoRequestJson<EngineInstanceCreateResponse>(
		`${scopePrefix}/engines/${encodeURIComponent(baseEngineId)}/instances`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({ display_name: displayName })
		},
		get(i18n).t('echo.api.engine_instance_create_error')
	);
}

export async function requestRenameEngineInstance(
	token: string,
	scopePrefix: '/llm-auth' | '/admin/models',
	engineId: string,
	displayName: string
): Promise<EngineInstanceRenameResponse> {
	return echoRequestJson<EngineInstanceRenameResponse>(
		`${scopePrefix}/engines/${encodeURIComponent(engineId)}/instance`,
		token,
		{
			method: 'PATCH',
			body: JSON.stringify({ display_name: displayName })
		},
		get(i18n).t('echo.api.engine_instance_rename_error')
	);
}

export async function requestDeleteEngineInstance(
	token: string,
	scopePrefix: '/llm-auth' | '/admin/models',
	engineId: string
): Promise<EngineInstanceDeleteResponse> {
	return echoRequestJson<EngineInstanceDeleteResponse>(
		`${scopePrefix}/engines/${encodeURIComponent(engineId)}/instance`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.engine_instance_delete_error')
	);
}

export const createUserEngineInstance = (
	token: string,
	baseEngineId: string,
	displayName = ''
): Promise<EngineInstanceCreateResponse> =>
	requestCreateEngineInstance(token, '/llm-auth', baseEngineId, displayName);

export const renameUserEngineInstance = (
	token: string,
	engineId: string,
	displayName: string
): Promise<EngineInstanceRenameResponse> =>
	requestRenameEngineInstance(token, '/llm-auth', engineId, displayName);

export const deleteUserEngineInstance = (
	token: string,
	engineId: string
): Promise<EngineInstanceDeleteResponse> =>
	requestDeleteEngineInstance(token, '/llm-auth', engineId);
