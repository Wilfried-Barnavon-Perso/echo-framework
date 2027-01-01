// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';

const PROMPTS_BASE = `${WEBUI_API_BASE_URL}/prompts`;

export interface PromptAccessGrant {
	id?: string;
	resource_type?: string;
	resource_id?: string;
	principal_type: 'user' | 'anyone';
	principal_id: string;
	permission: 'read' | 'write';
	created_at?: number;
}

export interface PromptUserInfo {
	id: string;
	name?: string;
	email?: string;
	role?: string;
	profile_image_url?: string;
}

export interface PromptModel {
	id: string;
	command: string;
	user_id: string;
	name: string;
	content: string;
	data?: Record<string, unknown> | null;
	meta?: Record<string, unknown> | null;
	tags?: string[] | null;
	is_active?: boolean | null;
	version_id?: string | null;
	created_at?: number | null;
	updated_at?: number | null;
	access_grants: PromptAccessGrant[];
}

export interface PromptAccessResponse extends PromptModel {
	user?: PromptUserInfo | null;
	write_access?: boolean | null;
}

export interface PromptAccessListResponse {
	items: PromptAccessResponse[];
	total: number;
}

export type PromptGrantInput = Pick<PromptAccessGrant, 'principal_type' | 'principal_id' | 'permission'>;

export interface PromptForm {
	command: string;
	name: string;
	content: string;
	data?: Record<string, unknown> | null;
	meta?: Record<string, unknown> | null;
	tags?: string[] | null;
	access_grants?: PromptGrantInput[] | null;
	version_id?: string | null;
	commit_message?: string | null;
	is_production?: boolean | null;
}

export interface PromptMetadataForm {
	name: string;
	command: string;
	tags?: string[] | null;
}

export interface PromptHistoryEntry {
	id: string;
	prompt_id: string;
	parent_id?: string | null;
	snapshot: Record<string, unknown>;
	user_id: string;
	commit_message?: string | null;
	created_at: number;
	user?: PromptUserInfo | null;
}

export interface PromptHistoryDiff {
	diff?: string;
	from_id?: string;
	to_id?: string;
	[key: string]: unknown;
}

export interface ListPromptsParams {
	query?: string;
	tag?: string;
	view_option?: string;
	order_by?: string;
	direction?: 'asc' | 'desc' | string;
	page?: number;
}

export const getPrompts = (token = ''): Promise<PromptModel[]> =>
	apiRequest<PromptModel[]>(`${PROMPTS_BASE}/`, { method: 'GET', token });

export const getPromptTags = (token = ''): Promise<string[]> =>
	apiRequest<string[]>(`${PROMPTS_BASE}/tags`, { method: 'GET', token });

export function listPrompts(token = '', params: ListPromptsParams = {}): Promise<PromptAccessListResponse> {
	const qs = new URLSearchParams();
	if (params.query) qs.set('query', params.query);
	if (params.tag) qs.set('tag', params.tag);
	if (params.view_option) qs.set('view_option', params.view_option);
	if (params.order_by) qs.set('order_by', params.order_by);
	if (params.direction) qs.set('direction', params.direction);
	qs.set('page', String(params.page ?? 1));
	return apiRequest<PromptAccessListResponse>(`${PROMPTS_BASE}/list?${qs.toString()}`, { method: 'GET', token });
}

export const createPrompt = (token: string, form: PromptForm): Promise<PromptModel> =>
	apiRequest<PromptModel>(`${PROMPTS_BASE}/create`, { method: 'POST', token, json: form });

export const getPromptById = (token: string, promptId: string): Promise<PromptAccessResponse> =>
	apiRequest<PromptAccessResponse>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}`, { method: 'GET', token });

export const updatePrompt = (token: string, promptId: string, form: PromptForm): Promise<PromptModel> =>
	apiRequest<PromptModel>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/update`, {
		method: 'POST', token, json: form
	});

export const updatePromptMeta = (token: string, promptId: string, form: PromptMetadataForm): Promise<PromptModel> =>
	apiRequest<PromptModel>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/update/meta`, {
		method: 'POST', token, json: form
	});

export const togglePrompt = (token: string, promptId: string): Promise<PromptModel> =>
	apiRequest<PromptModel>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/toggle`, { method: 'POST', token });

export const deletePrompt = (token: string, promptId: string): Promise<boolean> =>
	apiRequest<boolean>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/delete`, { method: 'DELETE', token });

export const getPromptHistory = (token: string, promptId: string, page = 0): Promise<PromptHistoryEntry[]> =>
	apiRequest<PromptHistoryEntry[]>(
		`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/history?page=${encodeURIComponent(page)}`,
		{ method: 'GET', token }
	);

export const getPromptHistoryEntry = (
	token: string,
	promptId: string,
	historyId: string
): Promise<PromptHistoryEntry> =>
	apiRequest<PromptHistoryEntry>(
		`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/history/${encodeURIComponent(historyId)}`,
		{ method: 'GET', token }
	);

export const getPromptHistoryDiff = (
	token: string,
	promptId: string,
	fromId: string,
	toId: string
): Promise<PromptHistoryDiff> =>
	apiRequest<PromptHistoryDiff>(
		`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/history/diff?${new URLSearchParams({ from_id: fromId, to_id: toId }).toString()}`,
		{ method: 'GET', token }
	);

export const restorePromptVersion = (token: string, promptId: string, versionId: string): Promise<PromptModel> =>
	apiRequest<PromptModel>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/update/version`, {
		method: 'POST', token, json: { version_id: versionId }
	});

export const updatePromptAccess = (
	token: string,
	promptId: string,
	accessGrants: PromptGrantInput[]
): Promise<PromptModel> =>
	apiRequest<PromptModel>(`${PROMPTS_BASE}/id/${encodeURIComponent(promptId)}/access/update`, {
		method: 'POST', token, json: { access_grants: accessGrants }
	});
