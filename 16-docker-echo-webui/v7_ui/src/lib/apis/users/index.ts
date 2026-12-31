// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { EchoHostSettings } from '$lib/types';
import { apiRequest } from '../http';

export async function getUserSettings(token = ''): Promise<EchoHostSettings> {
	return apiRequest<EchoHostSettings>(`${WEBUI_API_BASE_URL}/users/user/settings`, {
		method: 'GET',
		token
	});
}

export async function updateUserSettings(
	token: string,
	settings: EchoHostSettings
): Promise<EchoHostSettings> {
	return apiRequest<EchoHostSettings>(`${WEBUI_API_BASE_URL}/users/user/settings/update`, {
		method: 'POST',
		token,
		json: settings
	});
}

export async function updateUserTimezone(
	token: string,
	timezone: string
): Promise<{ status: boolean }> {
	return apiRequest<{ status: boolean }>(`${WEBUI_API_BASE_URL}/auths/update/timezone`, {
		method: 'POST',
		token,
		json: { timezone }
	});
}

export async function getUserInfo(token = ''): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${WEBUI_API_BASE_URL}/users/user/info`, {
		method: 'GET',
		token
	});
}
