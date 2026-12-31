// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL, WEBUI_BASE_URL } from '$lib/constants';
import type { EchoHostConfig, ModelItem, ToolItem, VersionInfo } from '$lib/types';
import { apiRequest } from './http';

export type ModelControl = {
	id: string;
	label?: string;
	[key: string]: unknown;
};

export async function getBackendConfig(): Promise<EchoHostConfig | null> {
	const res = await fetch(`${WEBUI_BASE_URL}/api/config`, {
		method: 'GET',
		credentials: 'include',
		redirect: 'manual',
		headers: { Accept: 'application/json' }
	});
	if (res.type === 'opaqueredirect' || (res.status >= 300 && res.status < 400)) {
		return null;
	}
	if (!res.ok) {
		throw new Error(`HTTP ${res.status}`);
	}
	return (await res.json()) as EchoHostConfig;
}

export async function getVersion(): Promise<VersionInfo> {
	return apiRequest<VersionInfo>(`${WEBUI_BASE_URL}/api/version`, { method: 'GET' });
}

export async function checkHealthHead(): Promise<boolean> {
	try {
		const res = await fetch(`${WEBUI_BASE_URL}/health`, {
			method: 'HEAD',
			credentials: 'include',
			cache: 'no-store'
		});
		return res.ok;
	} catch {
		return false;
	}
}

export async function getChangelog(): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${WEBUI_BASE_URL}/api/changelog`, {
		method: 'GET'
	});
}

export async function getUsage(token = ''): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${WEBUI_BASE_URL}/api/usage`, {
		method: 'GET',
		token
	});
}

export async function getModels(token = ''): Promise<ModelItem[]> {
	const res = await apiRequest<{ data?: ModelItem[] } | ModelItem[]>(`${WEBUI_BASE_URL}/api/models`, {
		method: 'GET',
		token
	});
	return Array.isArray(res) ? res : (res?.data ?? []);
}

export async function getTools(token = ''): Promise<ToolItem[]> {
	return apiRequest<ToolItem[]>(`${WEBUI_API_BASE_URL}/tools/`, {
		method: 'GET',
		token
	});
}

export async function generateTitle(
	token: string,
	model: string,
	messages: unknown[],
	chatId?: string
): Promise<string | null> {
	const res = await apiRequest<{ title?: string }>(`${WEBUI_API_BASE_URL}/tasks/title/completions`, {
		method: 'POST',
		token,
		json: { model, messages, chat_id: chatId }
	});
	return typeof res?.title === 'string' ? res.title : null;
}

export async function generateTags(
	token: string,
	model: string,
	messages: unknown[],
	chatId?: string
): Promise<string[]> {
	const res = await apiRequest<{ tags?: string[] }>(`${WEBUI_API_BASE_URL}/tasks/tags/completions`, {
		method: 'POST',
		token,
		json: { model, messages, chat_id: chatId }
	});
	return Array.isArray(res?.tags) ? res.tags : [];
}

export async function executeChatAction(
	token: string,
	actionId: string,
	body: Record<string, unknown>
): Promise<unknown> {
	return apiRequest(`${WEBUI_BASE_URL}/api/chat/actions/${encodeURIComponent(actionId)}`, {
		method: 'POST',
		token,
		json: body
	});
}

export async function stopTask(token: string, taskId: string): Promise<unknown> {
	return apiRequest(`${WEBUI_BASE_URL}/api/tasks/stop/${encodeURIComponent(taskId)}`, {
		method: 'POST',
		token
	});
}

export async function getTaskIdsByChatId(token: string, chatId: string): Promise<string[]> {
	const res = await apiRequest<{ task_ids?: string[] }>(
		`${WEBUI_BASE_URL}/api/tasks/chat/${encodeURIComponent(chatId)}`,
		{ method: 'GET', token }
	);
	return Array.isArray(res?.task_ids) ? res.task_ids : [];
}
