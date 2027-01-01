// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { get, writable } from 'svelte/store';
import {
	clearInbox,
	deleteInboxNotification,
	getInboxCount,
	getInboxPage,
	openInbox
} from '$lib/apis/notifications/inbox';
import type { InboxNotification } from '$lib/types';

export const inboxItems = writable<InboxNotification[]>([]);
export const inboxUnreadCount = writable<number>(0);
export const inboxNextCursor = writable<string | null>(null);
export const inboxLoading = writable<boolean>(false);
export const inboxOpen = writable<boolean>(false);

export const refreshInboxCount = async (token = ''): Promise<number> => {
	const { count } = await getInboxCount(token);
	inboxUnreadCount.set(count);
	return count;
};

export const refreshInbox = async (token = ''): Promise<void> => {
	inboxLoading.set(true);
	try {
		const page = await getInboxPage(token, null);
		inboxItems.set(page.items ?? []);
		inboxNextCursor.set(page.next_cursor ?? null);
		if (typeof page.unseen_count === 'number') {
			inboxUnreadCount.set(page.unseen_count);
		}
	} finally {
		inboxLoading.set(false);
	}
};

export const loadMoreInbox = async (token = ''): Promise<void> => {
	const cursor = get(inboxNextCursor);
	if (!cursor || get(inboxLoading)) return;
	inboxLoading.set(true);
	try {
		const page = await getInboxPage(token, cursor);
		const seen = new Set(get(inboxItems).map((item) => item.id));
		inboxItems.update((curr) => [
			...curr,
			...(page.items ?? []).filter((item) => !seen.has(item.id))
		]);
		inboxNextCursor.set(page.next_cursor ?? null);
	} finally {
		inboxLoading.set(false);
	}
};

export const markInboxOpened = async (token = ''): Promise<void> => {
	await openInbox(token);
	inboxUnreadCount.set(0);
};

export const removeInboxItem = async (token: string, id: string): Promise<void> => {
	await deleteInboxNotification(token, id);
	inboxItems.update((items) => items.filter((item) => item.id !== id));
};

export const clearInboxState = async (token = ''): Promise<void> => {
	await clearInbox(token);
	inboxItems.set([]);
	inboxNextCursor.set(null);
	inboxUnreadCount.set(0);
};
