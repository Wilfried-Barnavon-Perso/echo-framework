// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { ChatListItem, TagItem } from '$lib/types';
import { apiRequest } from '../http';

export async function getChatById(token: string, id: string): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}`,
		{ method: 'GET', token }
	);
}

export async function getChatList(token = '', page = 1): Promise<ChatListItem[]> {
	return apiRequest<ChatListItem[]>(`${WEBUI_API_BASE_URL}/chats/?page=${encodeURIComponent(page)}`, {
		method: 'GET',
		token
	});
}

export async function getPinnedChatList(token = ''): Promise<ChatListItem[]> {
	return apiRequest<ChatListItem[]>(`${WEBUI_API_BASE_URL}/chats/pinned`, {
		method: 'GET',
		token
	});
}

export async function getArchivedChatList(token = '', page = 1): Promise<ChatListItem[]> {
	return apiRequest<ChatListItem[]>(
		`${WEBUI_API_BASE_URL}/chats/archived?page=${encodeURIComponent(page)}`,
		{ method: 'GET', token }
	);
}

export async function getAllTags(token = ''): Promise<TagItem[]> {
	return apiRequest<TagItem[]>(`${WEBUI_API_BASE_URL}/chats/all/tags`, {
		method: 'GET',
		token
	});
}
