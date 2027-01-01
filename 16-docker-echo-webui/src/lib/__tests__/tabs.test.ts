// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	ECHO_PANEL_TAB_KINDS,
	activateTab,
	addTab,
	emptyTabs,
	mainChatTabId,
	moveTab,
	panelPositions,
	removeTab,
	resizeSplit,
	setMainChatTab,
	setSplitTabs,
	splitGroup,
	stripObsoleteEchoTabs,
	type PanelTab,
	type PanelTabs
} from '$lib/components/chat/ChatTabs/tabs';

describe('ChatTabs layout tree & obsolete tab pruning', () => {
	it('adds, activates, reorders, and removes tabs consistently', () => {
		let state = emptyTabs();
		state = setMainChatTab(state, true, 'Chat');
		state = addTab(state, { id: 'codex', kind: 'echo-codex', label: 'Codex' });
		state = addTab(state, { id: 'cognition', kind: 'echo-cognition', label: 'Cognition' });

		expect(state.tabs.map((t) => t.id)).toEqual([mainChatTabId, 'codex', 'cognition']);
		expect(state.activeId).toBe('cognition');

		state = moveTab(state, 'cognition', 0);
		expect(state.groups[0].tabIds).toEqual(['cognition', mainChatTabId, 'codex']);

		state = activateTab(state, 'codex');
		expect(state.activeId).toBe('codex');

		state = removeTab(state, 'codex');
		expect(state.activeId).toBe('cognition');
		expect(state.tabs.some((t) => t.id === 'codex')).toBe(false);
	});

	it('splits, resizes, computes positions, and collapses split layout', () => {
		let state = setMainChatTab(emptyTabs(), true, 'Chat');
		state = addTab(state, { id: 'browser', kind: 'echo-browser', label: 'Browser' });
		state = splitGroup(state, 'browser', state.activeGroupId, 'right');

		expect(state.groups).toHaveLength(2);
		expect(state.layout.type).toBe('split');
		if (state.layout.type !== 'split') throw new Error('Expected split layout');

		const resized = resizeSplit(state.layout, state.layout.id, 0.95);
		const pos = panelPositions(resized);
		expect(pos.dividers[0].ratio).toBe(0.8);
		expect(Object.keys(pos.groups)).toHaveLength(2);

		const collapsed = setSplitTabs(state, false);
		expect(collapsed.groups).toHaveLength(1);
		expect(collapsed.layout.type).toBe('group');
	});

	it('keeps all 8 ECHO tab kinds plus chat/preview/voice and purges obsolete kinds', () => {
		const validTabs: PanelTab[] = [
			...ECHO_PANEL_TAB_KINDS.map((kind) => ({ id: `ok-${kind}`, kind, label: kind })),
			{ id: 'ok-chat', kind: 'chat', label: 'Chat' },
			{ id: 'ok-preview', kind: 'preview', label: 'Preview' },
			{ id: 'ok-voice', kind: 'voice', label: 'Voice' }
		];
		const legacyKinds = ['comments', 'echo-vault', 'files', 'file', 'desktop', 'browser', 'side'];
		const obsoleteTabs = legacyKinds.map((kind) => ({
			id: `old-${kind}`,
			kind: kind as PanelTab['kind'],
			label: kind
		}));
		const allTabs = [...validTabs, ...obsoleteTabs];
		const state: PanelTabs = {
			tabs: allTabs,
			activeId: 'old-comments',
			history: ['ok-echo-cognition'],
			groups: [{ id: 'default', tabIds: allTabs.map((t) => t.id), activeId: 'old-comments' }],
			activeGroupId: 'default',
			layout: { type: 'group', groupId: 'default' }
		};

		const cleaned = stripObsoleteEchoTabs(state);
		const remainingIds = cleaned.tabs.map((t) => t.id);

		for (const kind of legacyKinds) {
			expect(remainingIds).not.toContain(`old-${kind}`);
		}
		for (const kind of ECHO_PANEL_TAB_KINDS) {
			expect(remainingIds).toContain(`ok-${kind}`);
		}
		expect(remainingIds).toContain('ok-chat');
		expect(remainingIds).toContain('ok-preview');
		expect(remainingIds).toContain('ok-voice');
		expect(cleaned.activeId).toBe('ok-echo-cognition');
	});

	it('deduplicates duplicate echo-desktop tabs sharing the same deviceId', () => {
		let state = emptyTabs();
		state = addTab(state, {
			id: 'desk-1',
			kind: 'echo-desktop',
			label: 'PC 1',
			desktopDeviceId: 'dev-a'
		});
		state = addTab(state, {
			id: 'desk-2',
			kind: 'echo-desktop',
			label: 'PC 1 dup',
			desktopDeviceId: 'dev-a'
		});
		state = addTab(state, {
			id: 'desk-3',
			kind: 'echo-desktop',
			label: 'PC 2',
			desktopDeviceId: 'dev-b'
		});

		const cleaned = stripObsoleteEchoTabs(state);
		expect(cleaned.tabs.map((t) => t.id)).toEqual(['desk-1', 'desk-3']);
	});
});
