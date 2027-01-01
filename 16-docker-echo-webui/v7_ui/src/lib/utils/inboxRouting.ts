// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { InboxNotification } from '$lib/types';

export type InboxRouteKind = 'channel' | 'automation' | 'calendar';

export interface ResolvedInboxRoute {
	kind: InboxRouteKind;
	href: string;
	id: string;
}

export function resolveInboxRoute(
	notification: Pick<InboxNotification, 'type' | 'object_type' | 'object_id' | 'meta'> | null | undefined
): ResolvedInboxRoute | null {
	if (!notification) return null;
	const rawType = String(notification.object_type ?? notification.type ?? '').toLowerCase();
	const rawId = String(
		notification.object_id ??
			notification.meta?.channel_id ??
			notification.meta?.automation_id ??
			notification.meta?.event_id ??
			''
	).trim();

	if (rawType.includes('channel')) {
		if (!rawId) return null;
		return {
			kind: 'channel',
			id: rawId,
			href: `/channels/${encodeURIComponent(rawId)}`
		};
	}

	if (rawType.includes('automation')) {
		return {
			kind: 'automation',
			id: rawId,
			href: rawId ? `/automations?id=${encodeURIComponent(rawId)}` : '/automations'
		};
	}

	if (rawType.includes('calendar') || rawType.includes('event')) {
		return {
			kind: 'calendar',
			id: rawId,
			href: rawId ? `/calendar?event=${encodeURIComponent(rawId)}` : '/calendar'
		};
	}

	return null;
}
