// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '$lib/apis/http';
import type { ChatViewState } from '$lib/components/chat/ChatTabs/tabs';

export interface FetchChatViewResponse {
	state: ChatViewState | null;
}

export interface PutChatViewResponse {
	updated_at: number;
}

export const fetchChatView = (token: string, chatId: string): Promise<FetchChatViewResponse> =>
	apiRequest<FetchChatViewResponse>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/view`,
		{
			method: 'GET',
			token
		}
	);

// Backend routers (echo_server and legacy echo_server) expose POST /{id}/view with { state }.
export const putChatView = (
	token: string,
	chatId: string,
	state: ChatViewState
): Promise<PutChatViewResponse> =>
	apiRequest<PutChatViewResponse>(
		`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/view`,
		{
			method: 'POST',
			token,
			json: { state }
		}
	);
