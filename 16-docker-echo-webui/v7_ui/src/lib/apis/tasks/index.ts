// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';

export interface TaskConfig {
	TASK_MODEL?: string | null;
	TASK_MODEL_EXTERNAL?: string | null;
	TASK_MODEL_PARAMS?: Record<string, unknown> | null;
	ENABLE_TITLE_GENERATION: boolean;
	TITLE_GENERATION_PROMPT_TEMPLATE: string;
	IMAGE_PROMPT_GENERATION_PROMPT_TEMPLATE: string;
	ENABLE_AUTOCOMPLETE_GENERATION: boolean;
	AUTOCOMPLETE_GENERATION_INPUT_MAX_LENGTH?: number | null;
	AUTOCOMPLETE_GENERATION_PROMPT_TEMPLATE: string;
	TAGS_GENERATION_PROMPT_TEMPLATE: string;
	FOLLOW_UP_GENERATION_PROMPT_TEMPLATE: string;
	ENABLE_FOLLOW_UP_GENERATION: boolean;
	ENABLE_TAGS_GENERATION: boolean;
	ENABLE_SEARCH_QUERY_GENERATION: boolean;
	ENABLE_RETRIEVAL_QUERY_GENERATION: boolean;
	QUERY_GENERATION_PROMPT_TEMPLATE: string;
	TOOLS_FUNCTION_CALLING_PROMPT_TEMPLATE: string;
	ENABLE_VOICE_MODE_PROMPT: boolean;
	VOICE_MODE_PROMPT_TEMPLATE?: string | null;
}

export async function getTaskConfig(token = ''): Promise<TaskConfig> {
	return apiRequest<TaskConfig>(`${WEBUI_API_BASE_URL}/tasks/config`, {
		method: 'GET',
		token
	});
}

export async function updateTaskConfig(token: string, config: TaskConfig): Promise<TaskConfig> {
	return apiRequest<TaskConfig>(`${WEBUI_API_BASE_URL}/tasks/config/update`, {
		method: 'POST',
		token,
		json: config
	});
}
