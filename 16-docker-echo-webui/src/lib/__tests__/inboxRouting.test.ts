// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import { resolveInboxRoute } from '$lib/utils/inboxRouting';

describe('inboxRouting resolver', () => {
	it('routes channel, automation and calendar notifications', () => {
		expect(
			resolveInboxRoute({ type: 'channel_mention', object_type: 'channel', object_id: 'ch-1' })
		).toEqual({ kind: 'channel', id: 'ch-1', href: '/channels/ch-1' });

		expect(
			resolveInboxRoute({ type: 'automation_run', object_type: 'automation', object_id: 'auto-9' })
		).toEqual({ kind: 'automation', id: 'auto-9', href: '/automations?id=auto-9' });

		expect(
			resolveInboxRoute({ type: 'calendar_reminder', object_type: 'calendar', object_id: 'ev-3' })
		).toEqual({ kind: 'calendar', id: 'ev-3', href: '/calendar?event=ev-3' });
	});

	it('returns null for comment or unknown notification types', () => {
		expect(
			resolveInboxRoute({ type: 'comment_reply', object_type: 'comment', object_id: 'c-1' })
		).toBeNull();
		expect(resolveInboxRoute({ type: 'system_notice' })).toBeNull();
		expect(resolveInboxRoute(null)).toBeNull();
	});
});
