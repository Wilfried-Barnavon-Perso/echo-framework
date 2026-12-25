import { describe, expect, it, vi } from 'vitest';

vi.hoisted(() => {
	if (typeof (globalThis as any).window === 'undefined') {
		(globalThis as any).window = { addEventListener: () => {} };
	}
});
vi.mock('$app/environment', () => ({ browser: true }));

import { serializeChatView } from '$lib/stores/chatViewStates';
import {
	activateTab,
	emptyTabs,
	mainChatTabId,
	openTab,
	openTabInSidePanel,
	panelPositions,
	setMainChatTab,
	splitTab,
	type PanelTab
} from './tabs';

const sideTab = (id: string): PanelTab => ({ id, kind: 'side', label: id });

describe('opening a tab in the side panel', () => {
	it('creates a right pane and keeps the main chat visible', () => {
		const initial = openTab(setMainChatTab(emptyTabs(), true), {
			id: 'files',
			kind: 'files',
			label: 'Files'
		});
		const state = openTabInSidePanel(initial, { ...sideTab('side-1'), initialPrompt: 'Hello' });
		const main = state.groups.find((group) => group.tabIds.includes(mainChatTabId))!;
		const side = state.groups.find((group) => group.tabIds.includes('side-1'))!;
		expect(state.groups).toHaveLength(2);
		expect(main.activeId).toBe(mainChatTabId);
		expect(main.tabIds).toContain('files');
		expect(state.activeId).toBe('side-1');
		expect(panelPositions(state.layout).groups[side.id].left).toBe(0.5);
		expect(state.tabs.find((tab) => tab.id === 'side-1')?.initialPrompt).toBe('Hello');
	});

	it('reuses the existing side pane when the main chat is focused', () => {
		let state = openTabInSidePanel(setMainChatTab(emptyTabs(), true), sideTab('side-1'));
		const sideGroupId = state.activeGroupId;
		const layout = state.layout;
		state = openTabInSidePanel(activateTab(state, mainChatTabId), sideTab('side-2'));
		expect(state.groups).toHaveLength(2);
		expect(state.layout).toEqual(layout);
		expect(state.activeGroupId).toBe(sideGroupId);
		expect(state.groups.find((group) => group.id === sideGroupId)?.tabIds).toEqual([
			'side-1',
			'side-2'
		]);
		expect(state.groups.find((group) => group.tabIds.includes(mainChatTabId))?.activeId).toBe(
			mainChatTabId
		);
	});

	it('uses the focused side pane when there are multiple splits', () => {
		let state = openTabInSidePanel(setMainChatTab(emptyTabs(), true), sideTab('side-1'));
		state = openTab(state, sideTab('side-2'));
		state = splitTab(state, 'side-2', state.activeGroupId, 'bottom');
		const sideGroupId = state.activeGroupId;
		const layout = state.layout;
		state = openTabInSidePanel(state, sideTab('side-3'));
		expect(state.groups).toHaveLength(3);
		expect(state.layout).toEqual(layout);
		expect(state.activeGroupId).toBe(sideGroupId);
		expect(state.activeId).toBe('side-3');
	});

	it('opens normally when the main chat is outside the tab layout', () => {
		const state = openTabInSidePanel(emptyTabs(), sideTab('side-1'));
		expect(state.groups).toHaveLength(1);
		expect(state.activeId).toBe('side-1');
	});
});

describe('serializeChatView terminal persistence', () => {
	const ALLOWED_TAB_KEYS = new Set([
		'id',
		'kind',
		'label',
		'terminalId',
		'terminalNumber',
		'chatId',
		'sideChatNumber',
		'path',
		'page',
		'sessionId',
		'directory',
		'terminalMode',
		'terminalAccountId',
		'terminalTarget',
		'agentLocked',
		'desktopDeviceId',
		'sideChatId'
	]);

	it('excludes terminal tabs without sessionId and keeps terminal tabs with sessionId without extra fields', () => {
		let panels = setMainChatTab(emptyTabs(), true);
		panels = openTab(panels, {
			id: 'term-orphan',
			kind: 'terminal',
			label: 'Terminal',
			terminalId: 'echo-coding-worker',
			terminalMode: 'local'
		});
		panels = openTab(panels, {
			id: 'term-valid',
			kind: 'terminal',
			label: 'SSH Prod',
			terminalId: 'echo-coding-worker',
			sessionId: 'term_abc123',
			terminalMode: 'ssh',
			terminalAccountId: 'prod',
			terminalTarget: 'ubuntu@10.0.0.10:22',
			agentLocked: true
		});

		const serialized = serializeChatView({
			schemaVersion: 1,
			selectedTerminalId: 'echo-coding-worker',
			panels
		});

		expect(serialized.panels.tabs.map((t) => t.id)).toEqual([mainChatTabId, 'term-valid']);
		const kept = serialized.panels.tabs.find((t) => t.id === 'term-valid')!;
		expect(kept.sessionId).toBe('term_abc123');
		expect(kept.terminalMode).toBe('ssh');
		expect(kept.agentLocked).toBe(true);
		for (const key of Object.keys(kept)) {
			expect(ALLOWED_TAB_KEYS.has(key)).toBe(true);
		}
	});

	it('excludes echo-side-chat tabs without sideChatId, keeps those with sideChatId, and allows multiple distinct tabs', () => {
		let panels = setMainChatTab(emptyTabs(), true);
		panels = openTab(panels, {
			id: 'echo-side-chat:orphan',
			kind: 'echo-side-chat',
			label: 'Side Chat',
			chatId: 'chat-1'
		});
		panels = openTab(panels, {
			id: 'echo-side-chat:1',
			kind: 'echo-side-chat',
			label: 'Side Chat #1',
			chatId: 'chat-1',
			sideChatId: 'side-abc'
		});
		panels = openTab(panels, {
			id: 'echo-side-chat:2',
			kind: 'echo-side-chat',
			label: 'Side Chat #2',
			chatId: 'chat-1',
			sideChatId: 'side-def'
		});

		const serialized = serializeChatView({
			schemaVersion: 1,
			selectedTerminalId: 'echo-coding-worker',
			panels
		});

		expect(serialized.panels.tabs.map((t) => t.id)).toEqual([
			mainChatTabId,
			'echo-side-chat:1',
			'echo-side-chat:2'
		]);
		const first = serialized.panels.tabs.find((t) => t.id === 'echo-side-chat:1')!;
		const second = serialized.panels.tabs.find((t) => t.id === 'echo-side-chat:2')!;
		expect(first.sideChatId).toBe('side-abc');
		expect(second.sideChatId).toBe('side-def');
		for (const key of Object.keys(first)) {
			expect(ALLOWED_TAB_KEYS.has(key)).toBe(true);
		}
	});
});
