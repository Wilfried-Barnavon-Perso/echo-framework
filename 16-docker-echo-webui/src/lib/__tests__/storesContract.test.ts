// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';

vi.mock('svelte-sonner', () => ({
	toast: {
		success: vi.fn(),
		error: vi.fn(),
		warning: vi.fn(),
		info: vi.fn()
	}
}));
import {
	chatId,
	config,
	mobile,
	settings,
	showOverview,
	showTabs,
	user,
	workspaceCounts
} from '$lib/stores';
import {
	getEchoHostComponents,
	registerEchoHostComponents,
	type EchoHostComponent
} from '$lib/stores/echo/hostComponents';
import {
	dispatchEchoWmFrameForTest,
	joinEchoChatRoom,
	leaveEchoChatRoom,
	markEchoChatRead,
	onEchoWmConnected,
	sendEchoChatTyping,
	subscribeEchoWmEvents
} from '$lib/stores/echo';

describe('v7_ui stores and DIP contracts', () => {
	it('exposes the 8 host stores expected by Zone A', () => {
		expect(typeof chatId.subscribe).toBe('function');
		expect(typeof showTabs.subscribe).toBe('function');
		expect(typeof showOverview.subscribe).toBe('function');
		expect(typeof mobile.subscribe).toBe('function');
		expect(typeof user.subscribe).toBe('function');
		expect(typeof config.subscribe).toBe('function');
		expect(typeof settings.subscribe).toBe('function');
		expect(Object.keys(get(workspaceCounts)).sort()).toEqual([
			'archived',
			'desktop',
			'metaArtifacts',
			'prompts',
			'skills',
			'vault'
		]);
	});

	it('exposes 5 DIP slots in hostComponents and allows registration', () => {
		const initial = getEchoHostComponents();
		expect(Object.keys(initial).sort()).toEqual([
			'AutomationModal',
			'Markdown',
			'Messages',
			'NativeDesktop',
			'RichTextInput'
		]);
		const dummy = (() => null) as unknown as EchoHostComponent;
		registerEchoHostComponents({ Markdown: dummy });
		expect(getEchoHostComponents().Markdown).toBe(dummy);
		registerEchoHostComponents({ Markdown: null });
	});

	it('dispatches open WM events and protocol_version=2 on connect', () => {
		const frames: string[] = [];
		let connectedVersion = 0;
		const unsubEvents = subscribeEchoWmEvents((f) => frames.push(f.type));
		const unsubConnected = onEchoWmConnected((info) => {
			connectedVersion = info.protocol_version;
		});

		dispatchEchoWmFrameForTest({ type: 'wm_connected', protocol_version: 2, client_id: 'c1' });
		dispatchEchoWmFrameForTest({ type: 'echo_access_updated' });
		dispatchEchoWmFrameForTest({ type: 'echo_notifications_changed' });
		dispatchEchoWmFrameForTest({
			type: 'echo_interaction_request',
			interaction_type: 'request:elicitation'
		});

		unsubEvents();
		unsubConnected();

		expect(connectedVersion).toBe(2);
		expect(frames).toEqual([
			'wm_connected',
			'echo_access_updated',
			'echo_notifications_changed',
			'echo_interaction_request'
		]);
	});

	it('exposes the 4 WM RPC helpers safely when WS is closed', () => {
		expect(joinEchoChatRoom('c1')).toBeNull();
		expect(leaveEchoChatRoom('c1')).toBeNull();
		expect(sendEchoChatTyping('c1', true)).toBeNull();
		expect(markEchoChatRead('c1')).toBeNull();
	});
});
