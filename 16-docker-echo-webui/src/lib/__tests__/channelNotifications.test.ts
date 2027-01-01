// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import { shouldNotifyChannelMessage } from '$lib/utils/channelNotifications';

describe('shouldNotifyChannelMessage', () => {
	it('notifies every message when channel is not muted', () => {
		expect(shouldNotifyChannelMessage(false, 'hello world', 'u-1')).toBe(true);
	});

	it('suppresses notifications when muted without direct mention', () => {
		expect(shouldNotifyChannelMessage(true, 'hello <@U:u-2|Bob>', 'u-1')).toBe(false);
		expect(shouldNotifyChannelMessage(true, 'plain text', 'u-1')).toBe(false);
	});

	it('notifies when muted if the current user is explicitly mentioned', () => {
		expect(shouldNotifyChannelMessage(true, 'ping <@U:u-1|Alice>', 'u-1')).toBe(true);
		expect(shouldNotifyChannelMessage(true, 'ping <@U:u-1>', 'u-1')).toBe(true);
	});
});
