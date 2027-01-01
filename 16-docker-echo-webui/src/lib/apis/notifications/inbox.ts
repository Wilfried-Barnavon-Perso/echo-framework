// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { SHELL_LIMITS, WEBUI_API_BASE_URL } from '$lib/constants';
import type { InboxNotification, InboxPage } from '$lib/types';
import { apiRequest } from '../http';

const INBOX_BASE = `${WEBUI_API_BASE_URL}/notifications/inbox`;

export async function openInbox(token = ''): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${INBOX_BASE}/open`, {
		method: 'POST',
		token
	});
}

export async function getInboxCount(token = ''): Promise<{ count: number }> {
	return apiRequest<{ count: number }>(`${INBOX_BASE}/count`, {
		method: 'GET',
		token
	});
}

export async function getInboxPage(
	token = '',
	cursor?: string | null,
	limit: number = SHELL_LIMITS.inboxPageSize
): Promise<InboxPage> {
	const params = new URLSearchParams({ limit: String(limit) });
	if (cursor) {
		params.set('cursor', cursor);
	}
	return apiRequest<InboxPage>(`${INBOX_BASE}?${params.toString()}`, {
		method: 'GET',
		token
	});
}

export async function markInboxNotificationRead(
	token: string,
	id: string
): Promise<InboxNotification> {
	return apiRequest<InboxNotification>(`${INBOX_BASE}/${encodeURIComponent(id)}`, {
		method: 'PATCH',
		token
	});
}

export async function deleteInboxNotification(
	token: string,
	id: string
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${INBOX_BASE}/${encodeURIComponent(id)}`, {
		method: 'DELETE',
		token
	});
}

export async function clearInbox(token = ''): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(INBOX_BASE, {
		method: 'DELETE',
		token
	});
}
