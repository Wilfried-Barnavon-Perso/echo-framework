// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import {
	resumeChatInNewSession,
	type ResumeChatResponse
} from '$lib/apis/echo/chat_actions';
import type { ChatListItem, TagItem } from '$lib/types';
import { apiRequest } from '../http';

export { resumeChatInNewSession };
export type { ResumeChatResponse };

export interface SharedChatItem {
	id: string;
	chat_id: string;
	user_id?: string;
	share_mode?: string | null;
	title?: string;
	created_at?: number;
	updated_at?: number;
	[key: string]: unknown;
}

export async function getChatById(
	token: string,
	id: string,
	options?: { windowed?: boolean; limit?: number }
): Promise<Record<string, unknown>> {
	const params = new URLSearchParams();
	if (options?.windowed) params.set('windowed', 'true');
	if (typeof options?.limit === 'number' && options.limit > 0) {
		params.set('limit', String(options.limit));
	}
	const qs = params.toString();
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}${qs ? `?${qs}` : ''}`,
		{ method: 'GET', token }
	);
}

export async function getChatByShareId(
	token: string,
	shareId: string
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/share/${encodeURIComponent(shareId)}`,
		{ method: 'GET', token }
	);
}

export async function cloneSharedChatById(
	token: string,
	id: string,
	title?: string
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/clone/shared`,
		{
			method: 'POST',
			token,
			json: title ? { title } : {}
		}
	);
}

export async function deleteChatMessageById(
	token: string,
	chatId: string,
	messageId: string
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}`,
		{ method: 'DELETE', token }
	);
}

export async function updateChatMessageById(
	token: string,
	chatId: string,
	messageId: string,
	body: Record<string, unknown>
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}`,
		{
			method: 'POST',
			token,
			json: body
		}
	);
}

export async function resolveChatMessageToolCall(
	token: string,
	chatId: string,
	messageId: string,
	payload: Record<string, unknown>
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}/resolve`,
		{
			method: 'POST',
			token,
			json: payload
		}
	);
}

export async function updateChatParams(
	token: string,
	chatId: string,
	params: Record<string, unknown>
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/params`,
		{
			method: 'PATCH',
			token,
			json: params
		}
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

export async function createNewChat(
	token: string,
	chat: Record<string, unknown>,
	folderId?: string | null
): Promise<Record<string, unknown> | null> {
	return apiRequest<Record<string, unknown> | null>(`${WEBUI_API_BASE_URL}/chats/new`, {
		method: 'POST',
		token,
		json: folderId !== undefined ? { chat, folder_id: folderId } : { chat }
	});
}

export async function updateChatById(
	token: string,
	id: string,
	payload: Record<string, unknown>
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}`,
		{
			method: 'POST',
			token,
			json: payload
		}
	);
}

export async function deleteChatById(token: string, id: string): Promise<boolean> {
	return apiRequest<boolean>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}`, {
		method: 'DELETE',
		token
	});
}

export async function getChatPinnedStatusById(token: string, id: string): Promise<boolean> {
	return apiRequest<boolean>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/pinned`, {
		method: 'GET',
		token
	});
}

export async function toggleChatPinById(token: string, id: string): Promise<ChatListItem> {
	return apiRequest<ChatListItem>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/pin`, {
		method: 'POST',
		token
	});
}

export async function toggleChatArchiveById(token: string, id: string): Promise<ChatListItem> {
	return apiRequest<ChatListItem>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/archive`,
		{
			method: 'POST',
			token
		}
	);
}

export async function updateChatFolderIdById(
	token: string,
	id: string,
	folderId: string | null
): Promise<ChatListItem> {
	return apiRequest<ChatListItem>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/folder`,
		{
			method: 'POST',
			token,
			json: { folder_id: folderId }
		}
	);
}

export async function cloneChatById(
	token: string,
	id: string,
	title?: string
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/clone`,
		{
			method: 'POST',
			token,
			json: title ? { title } : {}
		}
	);
}

export async function forkChatById(
	token: string,
	id: string,
	options: { title?: string; messageId?: string } = {}
): Promise<Record<string, unknown>> {
	const json: Record<string, unknown> = {};
	if (options.title) json.title = options.title;
	if (options.messageId) json.message_id = options.messageId;
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/fork`,
		{
			method: 'POST',
			token,
			json
		}
	);
}

export async function getChatShareById(
	token: string,
	id: string
): Promise<SharedChatItem | null> {
	return apiRequest<SharedChatItem | null>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/share`,
		{ method: 'GET', token }
	);
}

export async function shareChatById(
	token: string,
	id: string,
	shareMode?: string | null
): Promise<SharedChatItem> {
	return apiRequest<SharedChatItem>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/share`,
		{
			method: 'POST',
			token,
			json: shareMode !== undefined ? { share_mode: shareMode } : {}
		}
	);
}

export async function deleteSharedChatById(token: string, id: string): Promise<boolean> {
	return apiRequest<boolean>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/share`, {
		method: 'DELETE',
		token
	});
}

export async function markChatUnread(token: string, id: string): Promise<{ ok: boolean }> {
	return apiRequest<{ ok: boolean }>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/unread`,
		{ method: 'POST', token }
	);
}

export async function archiveAllChats(token = ''): Promise<boolean> {
	return apiRequest<boolean>(`${WEBUI_API_BASE_URL}/chats/archive/all`, {
		method: 'POST',
		token
	});
}

export async function unarchiveAllChats(token = ''): Promise<boolean> {
	return apiRequest<boolean>(`${WEBUI_API_BASE_URL}/chats/unarchive/all`, {
		method: 'POST',
		token
	});
}

export async function getChatsByFolderId(token: string, folderId: string): Promise<ChatListItem[]> {
	return apiRequest<ChatListItem[]>(
		`${WEBUI_API_BASE_URL}/chats/folder/${encodeURIComponent(folderId)}`,
		{ method: 'GET', token }
	);
}

export async function getArchivedChatCount(token = ''): Promise<number> {
	return apiRequest<number>(`${WEBUI_API_BASE_URL}/chats/archived/count`, {
		method: 'GET',
		token
	});
}

export async function importChats(
	token: string,
	chats: Record<string, unknown>[]
): Promise<Record<string, unknown>[]> {
	return apiRequest<Record<string, unknown>[]>(`${WEBUI_API_BASE_URL}/chats/import`, {
		method: 'POST',
		token,
		json: { chats }
	});
}

export async function getSharedChats(
	token = '',
	skip = 0,
	limit = 50
): Promise<SharedChatItem[]> {
	const params = new URLSearchParams({ skip: String(skip), limit: String(limit) });
	return apiRequest<SharedChatItem[]>(`${WEBUI_API_BASE_URL}/chats/shared?${params.toString()}`, {
		method: 'GET',
		token
	});
}

export async function getChatTagsById(token: string, id: string): Promise<TagItem[]> {
	return apiRequest<TagItem[]>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/tags`, {
		method: 'GET',
		token
	});
}

export async function addChatTagById(token: string, id: string, name: string): Promise<TagItem[]> {
	return apiRequest<TagItem[]>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/tags`, {
		method: 'POST',
		token,
		json: { name }
	});
}

export async function deleteChatTagById(
	token: string,
	id: string,
	name: string
): Promise<TagItem[]> {
	return apiRequest<TagItem[]>(`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(id)}/tags`, {
		method: 'DELETE',
		token,
		json: { name }
	});
}

export async function searchUserChats(
	token: string,
	text: string,
	options: { page?: number; includeArchived?: boolean } = {}
): Promise<ChatListItem[]> {
	const params = new URLSearchParams({
		text,
		page: String(options.page ?? 1),
		include_archived: String(Boolean(options.includeArchived))
	});
	return apiRequest<ChatListItem[]>(`${WEBUI_API_BASE_URL}/chats/search?${params.toString()}`, {
		method: 'GET',
		token
	});
}

export async function getAllChats(token = ''): Promise<Record<string, unknown>[]> {
	return apiRequest<Record<string, unknown>[]>(`${WEBUI_API_BASE_URL}/chats/all`, {
		method: 'GET',
		token
	});
}
