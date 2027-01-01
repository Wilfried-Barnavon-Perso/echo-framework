// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { Banner, ChatListItem, EchoHostSettings, EchoHostUser } from '$lib/types';
import type { Visibility } from '$lib/utils/ui-visibility';
import { apiRequest } from '../http';

export interface AdminUsersPage {
	users: Array<
		EchoHostUser & { last_active_at?: number; created_at?: number; updated_at?: number }
	>;
	total: number;
}

export interface AdminUserPreview {
	user: { id: string; name?: string };
	models?: { items: Array<{ id: string; name?: string }>; total: number };
	knowledge?: { items: Array<{ id: string; name?: string }>; total: number };
	tools?: { items: Array<{ id: string; name?: string }>; total: number };
}

export interface AdminFunctionItem {
	id: string;
	user_id?: string;
	name: string;
	type: string;
	content?: string;
	meta?: { description?: string; manifest?: Record<string, unknown>; [key: string]: unknown };
	is_active?: boolean;
	is_global?: boolean;
	created_at?: number;
	updated_at?: number;
}

export interface AdminConfigPayload {
	SHOW_ADMIN_DETAILS?: boolean;
	ADMIN_EMAIL?: string | null;
	WEBUI_URL?: string;
	ENABLE_LOGIN_FORM?: boolean;
	ENABLE_SIGNUP?: boolean;
	ENABLE_API_KEYS?: boolean;
	ENABLE_API_KEYS_ENDPOINT_RESTRICTIONS?: boolean;
	API_KEYS_ALLOWED_ENDPOINTS?: string;
	DEFAULT_USER_ROLE?: string;
	DEFAULT_INTERFACE_SETTINGS?: EchoHostSettings | null;
	I18N?: Record<string, Record<string, string>> | null;
	JWT_EXPIRES_IN?: string;
	RESPONSE_WATERMARK?: string | null;
	[key: string]: unknown;
}

export const getChatConfig = (token = ''): Promise<Record<string, unknown>> =>
	apiRequest<Record<string, unknown>>(`${WEBUI_API_BASE_URL}/chats/config`, { method: 'GET', token });

export const updateChatConfig = (
	token: string,
	payload: Record<string, unknown>
): Promise<Record<string, unknown>> =>
	apiRequest<Record<string, unknown>>(`${WEBUI_API_BASE_URL}/chats/config`, {
		method: 'POST',
		token,
		json: payload
	});

export const getAdminConfig = (token = ''): Promise<AdminConfigPayload> =>
	apiRequest<AdminConfigPayload>(`${WEBUI_API_BASE_URL}/auths/admin/config`, { method: 'GET', token });

export const updateAdminConfig = (
	token: string,
	payload: AdminConfigPayload
): Promise<AdminConfigPayload> =>
	apiRequest<AdminConfigPayload>(`${WEBUI_API_BASE_URL}/auths/admin/config`, {
		method: 'POST',
		token,
		json: payload
	});

export async function getDefaultInterfaceSettings(token = ''): Promise<EchoHostSettings> {
	const cfg = await getAdminConfig(token);
	return (cfg.DEFAULT_INTERFACE_SETTINGS ?? {}) as EchoHostSettings;
}

export async function updateDefaultInterfaceSettings(
	token: string,
	defaults: EchoHostSettings
): Promise<EchoHostSettings> {
	const current = await getAdminConfig(token);
	const updated = await updateAdminConfig(token, { ...current, DEFAULT_INTERFACE_SETTINGS: defaults });
	return (updated.DEFAULT_INTERFACE_SETTINGS ?? defaults) as EchoHostSettings;
}

export function getAdminUsers(
	token = '',
	params: { query?: string; orderBy?: string; direction?: string; page?: number } = {}
): Promise<AdminUsersPage> {
	const qs = new URLSearchParams();
	if (params.query) qs.set('query', params.query);
	if (params.orderBy) qs.set('order_by', params.orderBy);
	if (params.direction) qs.set('direction', params.direction);
	if (params.page && params.page > 0) qs.set('page', String(params.page));
	const suffix = qs.toString();
	return apiRequest<AdminUsersPage>(`${WEBUI_API_BASE_URL}/users/${suffix ? `?${suffix}` : ''}`, {
		method: 'GET',
		token
	});
}

export const getUserChatsByAdmin = (token: string, userId: string): Promise<ChatListItem[]> =>
	apiRequest<ChatListItem[]>(`${WEBUI_API_BASE_URL}/chats/list/user/${encodeURIComponent(userId)}`, {
		method: 'GET',
		token
	});

export const getUserPreviewByAdmin = (token: string, userId: string): Promise<AdminUserPreview> =>
	apiRequest<AdminUserPreview>(`${WEBUI_API_BASE_URL}/users/${encodeURIComponent(userId)}/preview`, {
		method: 'GET',
		token
	});

export const getBannersConfig = (token = ''): Promise<Banner[]> =>
	apiRequest<Banner[]>(`${WEBUI_API_BASE_URL}/configs/banners`, { method: 'GET', token });

export const setBannersConfig = (token: string, banners: Banner[]): Promise<Banner[]> =>
	apiRequest<Banner[]>(`${WEBUI_API_BASE_URL}/configs/banners`, { method: 'POST', token, json: { banners } });

export const setInterfaceVisibility = (
	token: string,
	visibility: Visibility
): Promise<{ visibility: Visibility }> =>
	apiRequest<{ visibility: Visibility }>(`${WEBUI_API_BASE_URL}/configs/interface/visibility`, {
		method: 'POST',
		token,
		json: { visibility }
	});

export const getFunctionsList = (token = ''): Promise<AdminFunctionItem[]> =>
	apiRequest<AdminFunctionItem[]>(`${WEBUI_API_BASE_URL}/functions/`, { method: 'GET', token });

export const getFunctionById = (token: string, id: string): Promise<AdminFunctionItem> =>
	apiRequest<AdminFunctionItem>(`${WEBUI_API_BASE_URL}/functions/id/${encodeURIComponent(id)}`, {
		method: 'GET',
		token
	});

export const updateMyProfile = (
	token: string,
	payload: { name: string; profile_image_url: string; gender: string }
): Promise<EchoHostUser> =>
	apiRequest<EchoHostUser>(`${WEBUI_API_BASE_URL}/auths/update/profile`, { method: 'POST', token, json: payload });

export const deleteAllMyChats = (token = ''): Promise<boolean> =>
	apiRequest<boolean>(`${WEBUI_API_BASE_URL}/chats/`, { method: 'DELETE', token });
