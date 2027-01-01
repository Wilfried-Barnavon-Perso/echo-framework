// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';

const FILES_BASE = `${WEBUI_API_BASE_URL}/files`;

export interface StoredFileItem {
	id: string;
	filename: string;
	user_id?: string;
	path?: string;
	hash?: string | null;
	meta?: {
		name?: string;
		content_type?: string;
		size?: number;
		[key: string]: unknown;
	};
	created_at?: number;
	updated_at?: number;
	[key: string]: unknown;
}

export interface FileListResponse {
	items: StoredFileItem[];
	total: number;
}

export async function getFiles(
	token = '',
	options: { content?: boolean; skip?: number; limit?: number } = {}
): Promise<FileListResponse> {
	const params = new URLSearchParams();
	if (options.content !== undefined) params.set('content', String(options.content));
	if (options.skip !== undefined) params.set('skip', String(options.skip));
	if (options.limit !== undefined) params.set('limit', String(options.limit));
	const qs = params.toString();
	return apiRequest<FileListResponse>(`${FILES_BASE}/${qs ? `?${qs}` : ''}`, {
		method: 'GET',
		token
	});
}

export async function deleteFileById(token: string, id: string): Promise<{ message: string }> {
	return apiRequest<{ message: string }>(`${FILES_BASE}/${encodeURIComponent(id)}`, {
		method: 'DELETE',
		token
	});
}

export function getFileContentUrl(id: string): string {
	return `${FILES_BASE}/${encodeURIComponent(id)}/content`;
}

export async function getFileBlob(token: string, id: string): Promise<Blob> {
	const headers = new Headers();
	if (token) headers.set('Authorization', `Bearer ${token}`);
	const res = await fetch(getFileContentUrl(id), {
		method: 'GET',
		credentials: 'include',
		headers
	});
	if (!res.ok) {
		throw new Error(`HTTP ${res.status}`);
	}
	return res.blob();
}
