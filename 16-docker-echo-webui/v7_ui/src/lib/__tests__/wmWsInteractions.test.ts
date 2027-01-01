// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';

vi.mock('svelte-sonner', () => ({
	toast: Object.assign(vi.fn(), {
		success: vi.fn(),
		error: vi.fn(),
		info: vi.fn(),
		warning: vi.fn()
	})
}));

import { dispatchEchoWmFrameForTest } from '$lib/stores/echo';
import {
	activeBrowserInteractions,
	chatActiveMap,
	chatPresenceMap,
	createChatTurnWsBridge,
	pushBrowserInteraction,
	removeBrowserInteraction
} from '$lib/stores/chatTurn';

describe('wmWsInteractions / createChatTurnWsBridge', () => {
	it('routes echo_turn_delta, echo_turn_status, echo_turn_meta, echo_chat_active, echo_chat_presence, and F5 reconnect', () => {
		const deltas: unknown[] = [];
		const statuses: unknown[] = [];
		const metas: unknown[] = [];
		const actives: boolean[] = [];
		const reconnects: number[] = [];

		const dispose = createChatTurnWsBridge('chat-1', {
			onDelta: (ev) => deltas.push(ev),
			onStatus: (ev) => statuses.push(ev),
			onMeta: (ev) => metas.push(ev),
			onActive: (active) => actives.push(active),
			onReconnect: (info) => reconnects.push(info.protocol_version)
		});

		dispatchEchoWmFrameForTest({
			type: 'echo_turn_delta',
			chat_id: 'chat-other',
			message_id: 'm9',
			content: 'ignored'
		});
		dispatchEchoWmFrameForTest({
			type: 'echo_turn_delta',
			chat_id: 'chat-1',
			message_id: 'm1',
			content: 'hello',
			done: false
		});
		dispatchEchoWmFrameForTest({
			type: 'echo_turn_status',
			chat_id: 'chat-1',
			message_id: 'm1',
			kind: 'running',
			description: 'Thinking'
		});
		dispatchEchoWmFrameForTest({
			type: 'echo_turn_meta',
			chat_id: 'chat-1',
			message_id: 'm1',
			meta_type: 'title',
			data: { title: 'New Title' }
		});
		dispatchEchoWmFrameForTest({
			type: 'echo_chat_active',
			chat_id: 'chat-1',
			active: true
		});
		dispatchEchoWmFrameForTest({
			type: 'echo_chat_presence',
			chat_id: 'chat-1',
			users: [{ user_id: 'u1', name: 'Alice', typing: true }]
		});
		dispatchEchoWmFrameForTest({
			type: 'wm_connected',
			protocol_version: 2,
			client_id: 'c1'
		});

		dispose();

		expect(deltas).toHaveLength(1);
		expect(statuses).toHaveLength(1);
		expect(metas).toHaveLength(1);
		expect(actives).toEqual([true]);
		expect(get(chatActiveMap)['chat-1']).toBe(true);
		expect(get(chatPresenceMap)['chat-1']).toEqual([{ user_id: 'u1', name: 'Alice', typing: true }]);
		expect(reconnects).toEqual([2]);
	});

	it('merges local elicitation interactions in FIFO selector', () => {
		pushBrowserInteraction({
			id: 'el-1',
			chatId: 'chat-fifo',
			messageId: 'm1',
			type: 'request:elicitation',
			data: { server_name: 'mcp', message: 'Enter key', mode: 'form' },
			deadlineAt: null
		});
		const store = activeBrowserInteractions('chat-fifo');
		expect(get(store).map((i) => i.id)).toEqual(['el-1']);
		removeBrowserInteraction('chat-fifo', 'el-1');
		expect(get(store)).toEqual([]);
	});
});
