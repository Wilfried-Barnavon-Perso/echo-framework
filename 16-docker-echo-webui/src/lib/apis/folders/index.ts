// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { ChatListItem, FolderItem } from '$lib/types';
import { apiRequest } from '../http';

const FOLDERS_BASE = `${WEBUI_API_BASE_URL}/folders`;

export interface FolderAccessGrant {
	principal_type: 'user';
	principal_id: string;
	permission: 'read' | 'write' | string;
}

export interface FolderDetail extends FolderItem {
	user_id?: string;
	share_mode?: string | null;
	permission?: string;
	access_grants?: FolderAccessGrant[];
	data?: Record<string, unknown>;
}

export interface FolderUpdatePayload {
	name?: string;
	data?: Record<string, unknown>;
	meta?: Record<string, unknown>;
}

export async function getFolders(token = ''): Promise<FolderDetail[]> {
	return apiRequest<FolderDetail[]>(`${FOLDERS_BASE}/`, {
		method: 'GET',
		token
	});
}

export async function createFolder(
	token: string,
	payload: FolderUpdatePayload & { parent_id?: string | null }
): Promise<FolderDetail> {
	return apiRequest<FolderDetail>(`${FOLDERS_BASE}/`, {
		method: 'POST',
		token,
		json: payload
	});
}

export async function getSharedFolders(token = ''): Promise<FolderDetail[]> {
	return apiRequest<FolderDetail[]>(`${FOLDERS_BASE}/shared`, {
		method: 'GET',
		token
	});
}

export async function getFolderById(token: string, id: string): Promise<FolderDetail> {
	return apiRequest<FolderDetail>(`${FOLDERS_BASE}/${encodeURIComponent(id)}`, {
		method: 'GET',
		token
	});
}

export async function updateFolderById(
	token: string,
	id: string,
	payload: FolderUpdatePayload
): Promise<FolderDetail> {
	return apiRequest<FolderDetail>(`${FOLDERS_BASE}/${encodeURIComponent(id)}/update`, {
		method: 'POST',
		token,
		json: payload
	});
}

export async function updateFolderParentIdById(
	token: string,
	id: string,
	parentId: string | null
): Promise<FolderDetail> {
	return apiRequest<FolderDetail>(`${FOLDERS_BASE}/${encodeURIComponent(id)}/update/parent`, {
		method: 'POST',
		token,
		json: { parent_id: parentId }
	});
}

export async function updateFolderIsExpandedById(
	token: string,
	id: string,
	isExpanded: boolean
): Promise<FolderDetail> {
	return apiRequest<FolderDetail>(`${FOLDERS_BASE}/${encodeURIComponent(id)}/update/expanded`, {
		method: 'POST',
		token,
		json: { is_expanded: isExpanded }
	});
}

export async function updateFolderAccessById(
	token: string,
	id: string,
	accessGrants: FolderAccessGrant[],
	shareMode?: string | null
): Promise<FolderDetail> {
	const json: { access_grants: FolderAccessGrant[]; share_mode?: string | null } = {
		access_grants: accessGrants
	};
	if (shareMode !== undefined) {
		json.share_mode = shareMode;
	}
	return apiRequest<FolderDetail>(`${FOLDERS_BASE}/${encodeURIComponent(id)}/access/update`, {
		method: 'POST',
		token,
		json
	});
}

export async function getSharedFolderChats(token: string, id: string): Promise<ChatListItem[]> {
	return apiRequest<ChatListItem[]>(`${FOLDERS_BASE}/${encodeURIComponent(id)}/shared/chats`, {
		method: 'GET',
		token
	});
}

export async function markFolderRead(
	token: string,
	id: string
): Promise<{ ok: boolean; count: number }> {
	return apiRequest<{ ok: boolean; count: number }>(
		`${FOLDERS_BASE}/${encodeURIComponent(id)}/read`,
		{
			method: 'POST',
			token
		}
	);
}

export async function deleteFolderById(
	token: string,
	id: string,
	deleteContents = true
): Promise<boolean> {
	const qs = `delete_contents=${encodeURIComponent(String(deleteContents))}`;
	return apiRequest<boolean>(`${FOLDERS_BASE}/${encodeURIComponent(id)}?${qs}`, {
		method: 'DELETE',
		token
	});
}
