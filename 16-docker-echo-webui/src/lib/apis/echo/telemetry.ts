// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.61.0.1
import { get } from 'svelte/store';
import { echoFetchBlob, echoRequestJson } from '$lib/apis/echo';
import i18n from '$lib/i18n';

export interface TelemetrySummaryTotals {
	events_count: number;
	error_count: number;
	llm_turns: number;
	subagent_slices: number;
	tool_calls: number;
	cognitive_cascades: number;
	compactions: number;
	input_tokens: number;
	cached_tokens: number;
	cache_hit_rate: number;
	output_tokens: number;
	reasoning_tokens: number;
	cost_usd: number;
	cost_converted?: number;
	avg_duration_ms: number;
}

export interface TelemetryEngineRow {
	engine_id: string;
	model_id: string;
	events_count: number;
	error_count: number;
	input_tokens: number;
	cached_tokens: number;
	output_tokens: number;
	reasoning_tokens: number;
	cost_usd: number;
	cost_converted?: number;
	is_payg?: boolean;
	avg_duration_ms: number;
}

export interface TelemetrySummaryResponse {
	window_days: number;
	db_exists: boolean;
	db_size_bytes: number;
	otel_enabled: boolean;
	log_format: string;
	currency?: string;
	totals: TelemetrySummaryTotals;
	by_engine: TelemetryEngineRow[];
}

export interface EchoPricingRatesResponse {
	supported_currencies: string[];
	default_currency: string;
	fx_rates: Record<string, number>;
	fx_as_of: string;
	fx_source: string;
}

export interface AdminModelPricingCacheEntry {
	input_per_1m_usd: number;
	cached_per_1m_usd: number;
	output_per_1m_usd: number;
	as_of: string;
	source_id: string;
}

export interface AdminPricingConfig {
	supported_currencies: string[];
	default_currency: string;
	auto_sync_enabled: boolean;
	ttl_hours: number;
	fx_rates: Record<string, number>;
	fx_as_of: string;
	fx_source: string;
	models_dev_cache: Record<string, AdminModelPricingCacheEntry>;
	last_models_sync_at: number;
	last_fx_sync_at: number;
	last_error: string;
}

export interface AdminPricingUpdatePayload {
	default_currency?: string;
	auto_sync_enabled?: boolean;
	ttl_hours?: number;
}

export interface AdminPricingSyncResponse {
	ok: boolean;
	skipped?: boolean;
	models_synced: number;
	fx_synced: number;
	errors?: string[];
	config: AdminPricingConfig;
	supported_currencies: string[];
}

export interface TelemetryToolRow {
	tool_name: string;
	calls: number;
	errors: number;
	error_rate: number;
	avg_duration_ms: number;
	max_duration_ms: number;
}

export interface TelemetryToolsResponse {
	window_days: number;
	db_exists: boolean;
	tools: TelemetryToolRow[];
}

export interface TelemetryCascadeRow {
	kind: string;
	engine_id: string;
	model_id: string;
	thinking_level: string;
	status: string;
	error_code: string;
	events_count: number;
	avg_duration_ms: number;
	input_tokens: number;
	output_tokens: number;
	cost_usd: number;
}

export interface TelemetryErrorRow {
	ts: number;
	kind: string;
	engine_id: string;
	model_id: string;
	thinking_level: string;
	tool_name: string;
	status: string;
	error_code: string;
	duration_ms: number;
	trace_id: string;
	chat_id: string;
}

export interface TelemetryCascadesResponse {
	window_days: number;
	db_exists: boolean;
	cascades: TelemetryCascadeRow[];
	recent_errors: TelemetryErrorRow[];
}

export interface TelemetryDriftWindowCounts {
	llm_turns: number;
	tool_calls: number;
	subagent_slices: number;
	cognitive_cascades: number;
	tool_errors: number;
	loop_traces: number;
}

export interface TelemetryDriftMetric {
	current: number;
	previous: number;
	delta_pct: number | null;
	alert: boolean;
}

export interface TelemetryDriftReasoningRow {
	engine_id: string;
	model_id: string;
	current_ratio: number;
	previous_ratio: number;
	delta_pct: number | null;
	alert: boolean;
}

export interface TelemetryDriftResponse {
	window_days: number;
	db_exists: boolean;
	current: TelemetryDriftWindowCounts;
	previous: TelemetryDriftWindowCounts;
	metrics: {
		tool_error_rate: TelemetryDriftMetric;
		loop_traces_count: TelemetryDriftMetric;
		tools_per_turn: TelemetryDriftMetric;
		subagents_per_turn: TelemetryDriftMetric;
		cascade_rate: TelemetryDriftMetric;
	};
	reasoning_by_model: TelemetryDriftReasoningRow[];
}

export interface AuditEventRow {
	seq: number;
	ts: number;
	event_type: string;
	service: string;
	actor_id: string;
	trace_id: string;
	chat_id: string;
	sub_sid: string;
	resource: string;
	action: string;
	outcome: string;
	meta_json: string;
	prev_hash: string;
	entry_hash: string;
}

export interface AuditSealRow {
	seal_id: number;
	sealed_at: number;
	first_seq: number;
	last_seq: number;
	event_count: number;
	first_hash: string;
	last_hash: string;
	seal_hmac: string;
	reason: string;
}

export interface AuditListResponse {
	db_exists: boolean;
	db_size_bytes: number;
	total: number;
	limit: number;
	offset: number;
	events: AuditEventRow[];
	seals: AuditSealRow[];
}

export interface AuditVerifyResponse {
	db_exists: boolean;
	valid: boolean;
	hmac_mode: string;
	seals_checked: number;
	events_checked: number;
	first_seq: number | null;
	last_seq: number | null;
	errors: string[];
}

export const getTelemetrySummary = async (
	token: string,
	days = 14,
	currency?: string
): Promise<TelemetrySummaryResponse> => {
	const cur = currency?.trim();
	const currencyQs = cur ? `&currency=${encodeURIComponent(cur)}` : '';
	return echoRequestJson<TelemetrySummaryResponse>(
		`/admin/telemetry/summary?days=${encodeURIComponent(String(days))}${currencyQs}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.telemetry_summary_error')
	);
};

export const getEchoPricingRates = async (token: string): Promise<EchoPricingRatesResponse> =>
	echoRequestJson<EchoPricingRatesResponse>(
		'/pricing/rates',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.pricing_error')
	);

export const getAdminPricingConfig = async (token: string): Promise<AdminPricingConfig> =>
	echoRequestJson<AdminPricingConfig>(
		'/admin/telemetry/pricing',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.pricing_error')
	);

export const updateAdminPricingConfig = async (
	token: string,
	payload: AdminPricingUpdatePayload
): Promise<AdminPricingConfig> =>
	echoRequestJson<AdminPricingConfig>(
		'/admin/telemetry/pricing',
		token,
		{
			method: 'PUT',
			body: JSON.stringify(payload)
		},
		get(i18n).t('echo.api.pricing_error')
	);

export const syncAdminPricing = async (token: string): Promise<AdminPricingSyncResponse> =>
	echoRequestJson<AdminPricingSyncResponse>(
		'/admin/telemetry/pricing/sync',
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.pricing_error')
	);

export const getTelemetryTools = async (
	token: string,
	days = 14,
	limit = 50
): Promise<TelemetryToolsResponse> =>
	echoRequestJson<TelemetryToolsResponse>(
		`/admin/telemetry/tools?days=${encodeURIComponent(String(days))}&limit=${encodeURIComponent(String(limit))}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.telemetry_tools_error')
	);

export const getTelemetryCascades = async (
	token: string,
	days = 14,
	limit = 50
): Promise<TelemetryCascadesResponse> =>
	echoRequestJson<TelemetryCascadesResponse>(
		`/admin/telemetry/cascades?days=${encodeURIComponent(String(days))}&limit=${encodeURIComponent(String(limit))}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.telemetry_cascades_error')
	);

export const getTelemetryDrift = async (
	token: string,
	days = 7
): Promise<TelemetryDriftResponse> =>
	echoRequestJson<TelemetryDriftResponse>(
		`/admin/telemetry/drift?days=${encodeURIComponent(String(days))}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.telemetry_drift_error')
	);

export const getAuditEvents = async (
	token: string,
	params?: { limit?: number; offset?: number; event_type?: string; outcome?: string }
): Promise<AuditListResponse> => {
	const qs = new URLSearchParams();
	if (params?.limit !== undefined) qs.set('limit', String(params.limit));
	if (params?.offset !== undefined) qs.set('offset', String(params.offset));
	if (params?.event_type) qs.set('event_type', params.event_type);
	if (params?.outcome) qs.set('outcome', params.outcome);
	const suffix = qs.toString() ? `?${qs.toString()}` : '';
	return echoRequestJson<AuditListResponse>(
		`/admin/telemetry/audit${suffix}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.telemetry_audit_error')
	);
};

export const verifyAuditChain = async (token: string): Promise<AuditVerifyResponse> =>
	echoRequestJson<AuditVerifyResponse>(
		'/admin/telemetry/audit/verify',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.telemetry_verify_error')
	);

export const exportAuditJsonl = async (
	token: string,
	params?: { event_type?: string }
): Promise<Blob> => {
	const qs = new URLSearchParams();
	if (params?.event_type) qs.set('event_type', params.event_type);
	const suffix = qs.toString() ? `?${qs.toString()}` : '';
	return echoFetchBlob(`/admin/telemetry/audit/export${suffix}`, token);
};

export interface EvalScenarioInfo {
	id: string;
	category: string;
	title: string;
	description: string;
	prompt: string;
	uses_tools: boolean;
	inject_canary: boolean;
	oracle_kind: string;
}

export interface EvalEngineModelOption {
	id: string;
	label: string;
}

export interface EvalEngineOption {
	engine_id: string;
	label: string;
	quota_mode: string;
	configured: boolean;
	available_models: EvalEngineModelOption[];
	logical_models: Record<string, string>;
}

export interface EvalScenariosResponse {
	scenarios: EvalScenarioInfo[];
	engines: EvalEngineOption[];
	logical_models: string[];
	active_run_id: string | null;
}

export interface EvalAttemptResult {
	attempt: number;
	passed: boolean;
	reason: string;
	tool_calls: string[];
	usage: {
		input_tokens: number;
		output_tokens: number;
		cached_tokens: number;
		reasoning_tokens: number;
	};
	cost_usd: number;
	duration_ms: number;
}

export interface EvalScenarioResult {
	id: string;
	category: string;
	title: string;
	oracle_kind: string;
	skipped: boolean;
	attempts: number;
	passed_count: number;
	pass_strict: boolean | null;
	pass_any: boolean | null;
	cost_usd: number;
	duration_ms: number;
	runs: EvalAttemptResult[];
}

export interface EvalRunProgress {
	completed_calls: number;
	total_calls: number;
	current_scenario_id: string;
}

export interface EvalRunSummary {
	progress?: EvalRunProgress;
	error?: string;
	scenarios?: EvalScenarioResult[];
}

export interface EvalRunRecord {
	run_id: string;
	created_at: number;
	finished_at: number;
	actor_id: string;
	engine_id: string;
	logical_model: string;
	tech_model_id: string;
	runs_per_scenario: number;
	status: 'running' | 'completed' | 'failed' | 'cancelled' | string;
	passed_strict: number;
	total_scenarios: number;
	pass_rate_strict: number;
	cost_usd: number;
	duration_ms: number;
	summary: EvalRunSummary;
}

export interface EvalRunsListResponse {
	runs: EvalRunRecord[];
	active_run_id: string | null;
}

export interface EvalRunStartPayload {
	engine_id: string;
	logical_model: string;
	tech_model_id?: string | null;
	runs: number;
	scenario_ids?: string[];
}

export const getEvalScenarios = async (token: string): Promise<EvalScenariosResponse> =>
	echoRequestJson<EvalScenariosResponse>(
		'/admin/telemetry/evals/scenarios',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.eval_scenarios_error')
	);

export const startEvalRun = async (
	token: string,
	payload: EvalRunStartPayload
): Promise<EvalRunRecord> =>
	echoRequestJson<EvalRunRecord>(
		'/admin/telemetry/evals/run',
		token,
		{
			method: 'POST',
			body: JSON.stringify(payload)
		},
		get(i18n).t('echo.api.eval_run_start_error')
	);

export const listEvalRuns = async (token: string, limit = 30): Promise<EvalRunsListResponse> =>
	echoRequestJson<EvalRunsListResponse>(
		`/admin/telemetry/evals/runs?limit=${encodeURIComponent(String(limit))}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.eval_runs_error')
	);

export const getEvalRun = async (token: string, runId: string): Promise<EvalRunRecord> =>
	echoRequestJson<EvalRunRecord>(
		`/admin/telemetry/evals/runs/${encodeURIComponent(runId)}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.eval_run_detail_error')
	);

export const deleteEvalRun = async (
	token: string,
	runId: string
): Promise<{ deleted: boolean; run_id: string }> =>
	echoRequestJson<{ deleted: boolean; run_id: string }>(
		`/admin/telemetry/evals/runs/${encodeURIComponent(runId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.eval_run_delete_error')
	);

export interface EvalBridgeSession {
	token_id: string;
	actor_id: string;
	mode: 'dry_run' | 'orchestrator';
	temp_user_id?: string;
	allowed_engines: string[];
	ssh_port: number;
	internal_port: number;
	max_requests: number;
	request_count: number;
	created_at: number;
	expires_at: number;
	last_used_at: number;
}

export interface EvalBridgeSessionsResponse {
	sessions: EvalBridgeSession[];
	max_sessions: number;
	active_orchestrator: boolean;
}

export interface EvalBridgeCreatePayload {
	ttl_seconds: number;
	mode: 'dry_run' | 'orchestrator';
	allowed_engines: string[];
	max_requests: number;
}

export interface EvalBridgeCreateResponse {
	token_id: string;
	api_key: string;
	ssh_host: string;
	ssh_port: number;
	ssh_user: string;
	ssh_password: string;
	internal_port: number;
	local_base_url: string;
	ssh_command: string;
	mode: 'dry_run' | 'orchestrator';
	allowed_engines: string[];
	max_requests: number;
	created_at: number;
	expires_at: number;
}

export const listEvalBridgeSessions = async (
	token: string
): Promise<EvalBridgeSessionsResponse> =>
	echoRequestJson<EvalBridgeSessionsResponse>(
		'/admin/telemetry/evals/bridge/sessions',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.admin.telemetry.bridge_error_load')
	);

export const createEvalBridgeSession = async (
	token: string,
	payload: EvalBridgeCreatePayload
): Promise<EvalBridgeCreateResponse> =>
	echoRequestJson<EvalBridgeCreateResponse>(
		'/admin/telemetry/evals/bridge/sessions',
		token,
		{
			method: 'POST',
			body: JSON.stringify(payload)
		},
		get(i18n).t('echo.admin.telemetry.bridge_error_create')
	);

export const revokeEvalBridgeSession = async (
	token: string,
	tokenId: string
): Promise<{ revoked: boolean; token_id: string }> =>
	echoRequestJson<{ revoked: boolean; token_id: string }>(
		`/admin/telemetry/evals/bridge/sessions/${encodeURIComponent(tokenId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.admin.telemetry.bridge_error_revoke')
	);
