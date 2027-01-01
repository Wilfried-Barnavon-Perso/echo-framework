// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';

const AUTOMATIONS_BASE = `${WEBUI_API_BASE_URL}/automations`;

export type AutomationTargetType = 'chat' | 'existing_chat' | 'persistent_chat' | 'channel';

export interface AutomationTarget {
	type: AutomationTargetType;
	channel_id?: string | null;
	chat_id?: string | null;
}

export interface AutomationTerminalConfig {
	server_id: string;
	cwd?: string | null;
}

export interface AutomationData {
	prompt: string;
	model_id: string;
	rrule: string;
	terminal?: AutomationTerminalConfig | null;
	target?: AutomationTarget | null;
}

export interface AutomationRunModel {
	id: string;
	automation_id: string;
	chat_id?: string | null;
	status: 'queued' | 'running' | 'success' | 'error' | string;
	error?: string | null;
	created_at: number;
}

export interface AutomationModel {
	id: string;
	user_id: string;
	folder_id?: string | null;
	name: string;
	data: AutomationData;
	meta?: Record<string, unknown> | null;
	is_active: boolean;
	last_run_at?: number | null;
	next_run_at?: number | null;
	created_at: number;
	updated_at: number;
}

export interface AutomationResponse extends AutomationModel {
	last_run?: AutomationRunModel | null;
	next_runs?: number[] | null;
	target_chat_title?: string | null;
	target_chat_exists?: boolean | null;
}

export interface AutomationForm {
	name: string;
	folder_id?: string | null;
	data: AutomationData;
	meta?: Record<string, unknown> | null;
	is_active?: boolean;
}

export interface AutomationListResponse {
	items: AutomationResponse[];
	total: number;
}

export interface ListAutomationsParams {
	query?: string;
	status?: 'active' | 'paused' | string;
	folder_id?: string;
	page?: number;
}

export async function listAutomations(
	token = '',
	params: ListAutomationsParams = {}
): Promise<AutomationListResponse> {
	const qs = new URLSearchParams();
	if (params.query) qs.set('query', params.query);
	if (params.status) qs.set('status', params.status);
	if (params.folder_id) qs.set('folder_id', params.folder_id);
	qs.set('page', String(params.page ?? 1));
	return apiRequest<AutomationListResponse>(`${AUTOMATIONS_BASE}/list?${qs.toString()}`, {
		method: 'GET',
		token
	});
}

export async function getAutomationById(
	token: string,
	id: string
): Promise<AutomationResponse> {
	return apiRequest<AutomationResponse>(`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}`, {
		method: 'GET',
		token
	});
}

export async function createAutomation(
	token: string,
	form: AutomationForm
): Promise<AutomationResponse> {
	return apiRequest<AutomationResponse>(`${AUTOMATIONS_BASE}/create`, {
		method: 'POST',
		token,
		json: form
	});
}

export async function updateAutomation(
	token: string,
	id: string,
	form: AutomationForm
): Promise<AutomationResponse> {
	return apiRequest<AutomationResponse>(`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}/update`, {
		method: 'POST',
		token,
		json: form
	});
}

export async function deleteAutomation(token: string, id: string): Promise<boolean> {
	return apiRequest<boolean>(`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}/delete`, {
		method: 'DELETE',
		token
	});
}

export async function toggleAutomation(
	token: string,
	id: string
): Promise<AutomationResponse> {
	return apiRequest<AutomationResponse>(`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}/toggle`, {
		method: 'POST',
		token
	});
}

export async function runAutomation(token: string, id: string): Promise<AutomationResponse> {
	return apiRequest<AutomationResponse>(`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}/run`, {
		method: 'POST',
		token
	});
}

export async function getAutomationRuns(
	token: string,
	id: string,
	skip = 0,
	limit = 50
): Promise<AutomationRunModel[]> {
	const qs = new URLSearchParams({ skip: String(skip), limit: String(limit) });
	return apiRequest<AutomationRunModel[]>(
		`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}/runs?${qs.toString()}`,
		{ method: 'GET', token }
	);
}

export async function getAutomationRunById(
	token: string,
	id: string,
	runId: string
): Promise<AutomationRunModel> {
	return apiRequest<AutomationRunModel>(
		`${AUTOMATIONS_BASE}/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`,
		{ method: 'GET', token }
	);
}
