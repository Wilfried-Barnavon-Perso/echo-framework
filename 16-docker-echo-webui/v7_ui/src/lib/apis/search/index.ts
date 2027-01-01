// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';

export interface SearchWorkspaceOptions {
	sharing?: string;
	scope?: string;
	page?: number;
	pageSize?: number;
}

export interface SearchWorkspaceItem {
	id: string;
	title?: string;
	snippet?: string;
	kind?: string;
	type?: string;
	folder_id?: string | null;
	pinned?: boolean;
	archived?: boolean;
	shared?: boolean;
	updated_at?: number;
	[key: string]: unknown;
}

export interface SearchWorkspaceResult {
	items?: SearchWorkspaceItem[];
	chats?: SearchWorkspaceItem[];
	folders?: SearchWorkspaceItem[];
	total?: number;
	page?: number;
	page_size?: number;
	[key: string]: unknown;
}

export async function searchWorkspace(
	token: string,
	query: string,
	options: SearchWorkspaceOptions = {}
): Promise<SearchWorkspaceResult> {
	const params = new URLSearchParams();
	params.set('query', query);
	if (options.sharing !== undefined) params.set('sharing', options.sharing);
	if (options.scope !== undefined) params.set('scope', options.scope);
	if (options.page !== undefined) params.set('page', String(options.page));
	if (options.pageSize !== undefined) params.set('page_size', String(options.pageSize));
	return apiRequest<SearchWorkspaceResult>(`${WEBUI_API_BASE_URL}/search/?${params.toString()}`, {
		method: 'GET',
		token
	});
}
