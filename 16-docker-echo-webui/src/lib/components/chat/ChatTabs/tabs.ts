// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { v4 as uuidv4 } from 'uuid';
import type { TerminalConnection } from '$lib/apis/terminal';

export const ECHO_PANEL_TAB_KINDS = [
	'echo-cognition',
	'echo-codex',
	'echo-browser',
	'echo-canvas',
	'echo-desktop',
	'echo-side-chat',
	'terminal',
	'echo-sftp'
] as const;

export const ALLOWED_PANEL_TAB_KINDS = [
	...ECHO_PANEL_TAB_KINDS,
	'chat',
	'preview',
	'voice'
] as const;

export type EchoPanelTabKind = (typeof ECHO_PANEL_TAB_KINDS)[number];
export type PanelTabKind = (typeof ALLOWED_PANEL_TAB_KINDS)[number];

const ALLOWED_KIND_SET: ReadonlySet<string> = new Set(ALLOWED_PANEL_TAB_KINDS);

export type PanelTab = {
	id: string;
	kind: PanelTabKind;
	label: string;
	initialPrompt?: string;
	chatId?: string;
	sideChatNumber?: number;
	sideChatId?: string;
	terminalId?: string;
	terminalNumber?: number;
	path?: string;
	page?: number | null;
	sessionId?: string;
	directory?: string;
	dirty?: boolean;
	untitled?: boolean;
	connection?: TerminalConnection;
	browserBaseUrl?: string;
	terminalMode?: 'local' | 'ssh' | 'windows';
	terminalAccountId?: string;
	terminalTarget?: string;
	agentLocked?: boolean;
	desktopDeviceId?: string;
};

export type PanelGroup = {
	id: string;
	tabIds: string[];
	activeId: string;
};

export type SplitEdge = 'left' | 'right' | 'top' | 'bottom';

export type PanelLayout =
	| { type: 'group'; groupId: string }
	| {
			type: 'split';
			id: string;
			direction: 'horizontal' | 'vertical';
			ratio: number;
			first: PanelLayout;
			second: PanelLayout;
	  };

export type PanelTabs = {
	tabs: PanelTab[];
	activeId: string;
	history: string[];
	groups: PanelGroup[];
	activeGroupId: string;
	layout: PanelLayout;
};

export type ChatViewState = {
	schemaVersion: 1;
	selectedTerminalId: string | null;
	panels: PanelTabs;
};

export type PanelRect = {
	left: number;
	top: number;
	width: number;
	height: number;
};

export type PanelDivider = PanelRect & {
	id: string;
	direction: 'horizontal' | 'vertical';
	ratio: number;
};

export const mainChatTabId = 'main-chat';

export const emptyTabs = (): PanelTabs => ({
	tabs: [],
	activeId: '',
	history: [],
	groups: [{ id: 'default', tabIds: [], activeId: '' }],
	activeGroupId: 'default',
	layout: { type: 'group', groupId: 'default' }
});

export function activateTab(state: PanelTabs, id: string): PanelTabs {
	const group = state.groups.find((item) => item.tabIds.includes(id));
	if (!group || (state.activeId === id && group.activeId === id)) return state;
	return {
		...state,
		activeId: id,
		activeGroupId: group.id,
		groups: state.groups.map((item) => (item.id === group.id ? { ...item, activeId: id } : item)),
		history: [
			...state.history.filter((entry) => entry !== id && entry !== state.activeId),
			state.activeId
		].filter(Boolean)
	};
}

export function addTab(state: PanelTabs, tab: PanelTab): PanelTabs {
	return activateTab(
		state.tabs.some((item) => item.id === tab.id)
			? state
			: {
					...state,
					tabs: [...state.tabs, tab],
					groups: state.groups.map((group) =>
						group.id === state.activeGroupId
							? { ...group, tabIds: [...group.tabIds, tab.id] }
							: group
					)
				},
		tab.id
	);
}

function removeLayoutGroup(layout: PanelLayout, groupId: string): PanelLayout | null {
	if (layout.type === 'group') return layout.groupId === groupId ? null : layout;
	const first = removeLayoutGroup(layout.first, groupId);
	const second = removeLayoutGroup(layout.second, groupId);
	return first && second ? { ...layout, first, second } : (first ?? second);
}

function removeFromGroup(state: PanelTabs, id: string): PanelTabs {
	const source = state.groups.find((group) => group.tabIds.includes(id));
	if (!source) return state;
	const tabIds = source.tabIds.filter((tabId) => tabId !== id);
	const activeId =
		source.activeId === id
			? ([...state.history].reverse().find((tabId) => tabIds.includes(tabId)) ??
				tabIds[Math.max(0, source.tabIds.indexOf(id) - 1)] ??
				'')
			: source.activeId;
	const groups =
		tabIds.length || state.groups.length === 1
			? state.groups.map((group) =>
					group.id === source.id ? { ...group, tabIds, activeId } : group
				)
			: state.groups.filter((group) => group.id !== source.id);
	const activeGroup = groups.find((group) => group.id === state.activeGroupId) ?? groups[0];
	const nextLayout = groups.some((group) => group.id === source.id)
		? state.layout
		: (removeLayoutGroup(state.layout, source.id) ?? { type: 'group', groupId: activeGroup.id });
	return {
		...state,
		groups,
		activeGroupId: activeGroup.id,
		activeId: activeGroup.activeId,
		layout: nextLayout,
		history: state.history.filter((entry) => entry !== id)
	};
}

export function removeTab(state: PanelTabs, id: string): PanelTabs {
	if (!state.tabs.some((tab) => tab.id === id)) return state;
	return {
		...removeFromGroup(state, id),
		tabs: state.tabs.filter((tab) => tab.id !== id)
	};
}

export function moveTab(state: PanelTabs, id: string, to: number): PanelTabs {
	const group = state.groups.find((item) => item.tabIds.includes(id));
	if (!group) return state;
	const from = group.tabIds.indexOf(id);
	if (to < 0 || to >= group.tabIds.length || from === to) return state;
	const tabIds = [...group.tabIds];
	tabIds.splice(to, 0, tabIds.splice(from, 1)[0]);
	return {
		...state,
		groups: state.groups.map((item) => (item.id === group.id ? { ...item, tabIds } : item))
	};
}

export function moveTabToGroup(state: PanelTabs, id: string, groupId: string): PanelTabs {
	const target = state.groups.find((group) => group.id === groupId);
	if (!target || !state.tabs.some((tab) => tab.id === id)) return state;
	if (target.tabIds.includes(id)) return activateTab(state, id);
	const next = removeFromGroup(state, id);
	return activateTab(
		{
			...next,
			groups: next.groups.map((group) =>
				group.id === groupId ? { ...group, tabIds: [...group.tabIds, id] } : group
			)
		},
		id
	);
}

export function splitGroup(
	state: PanelTabs,
	id: string,
	groupId: string,
	edge: SplitEdge
): PanelTabs {
	const source = state.groups.find((group) => group.tabIds.includes(id));
	if (!source || !state.groups.some((group) => group.id === groupId)) return state;
	if (source.id === groupId && source.tabIds.length === 1) return state;
	const next = removeFromGroup(state, id);
	const newGroup: PanelGroup = { id: uuidv4(), tabIds: [id], activeId: id };
	const replace = (layout: PanelLayout): PanelLayout => {
		if (layout.type === 'group') {
			if (layout.groupId !== groupId) return layout;
			const leaf: PanelLayout = { type: 'group', groupId: newGroup.id };
			const before = edge === 'left' || edge === 'top';
			return {
				type: 'split',
				id: uuidv4(),
				direction: edge === 'left' || edge === 'right' ? 'horizontal' : 'vertical',
				ratio: 0.5,
				first: before ? leaf : layout,
				second: before ? layout : leaf
			};
		}
		return { ...layout, first: replace(layout.first), second: replace(layout.second) };
	};
	return activateTab(
		{ ...next, groups: [...next.groups, newGroup], layout: replace(next.layout) },
		id
	);
}

export function setSplitTabs(state: PanelTabs, split: boolean): PanelTabs {
	if (!split) {
		if (state.groups.length === 1) return state;
		return {
			...state,
			groups: [
				{
					id: state.activeGroupId,
					tabIds: state.groups.flatMap((group) => group.tabIds),
					activeId: state.activeId
				}
			],
			layout: { type: 'group', groupId: state.activeGroupId }
		};
	}
	const group = state.groups.find((item) => item.tabIds.includes(mainChatTabId));
	if (!group || group.tabIds.length < 2) return state;
	return activateTab(splitGroup(state, mainChatTabId, group.id, 'left'), state.activeId);
}

export function setMainChatTab(state: PanelTabs, visible: boolean, label = 'Chat'): PanelTabs {
	if (!visible) {
		return setSplitTabs(removeTab(state, mainChatTabId), false);
	}
	if (state.tabs.some((tab) => tab.id === mainChatTabId)) return state;
	const groupId = state.activeGroupId;
	const next: PanelTabs = {
		...state,
		tabs: [{ id: mainChatTabId, kind: 'chat', label }, ...state.tabs],
		groups: state.groups.map((group) =>
			group.id === groupId
				? {
						...group,
						tabIds: [mainChatTabId, ...group.tabIds],
						activeId: group.activeId || mainChatTabId
					}
				: group
		)
	};
	return activateTab(next, state.activeId || mainChatTabId);
}

export function openTabInSidePanel(state: PanelTabs, tab: PanelTab): PanelTabs {
	const mainGroup = state.groups.find((group) => group.tabIds.includes(mainChatTabId));
	if (!mainGroup) return addTab(state, tab);
	if (state.tabs.some((item) => item.id === tab.id) && !mainGroup.tabIds.includes(tab.id)) {
		return activateTab(state, tab.id);
	}
	const sideGroup =
		state.groups.find((group) => group.id === state.activeGroupId && group.id !== mainGroup.id) ??
		state.groups.find((group) => group.id !== mainGroup.id);
	const next = addTab(activateTab(state, mainChatTabId), tab);
	return sideGroup
		? moveTabToGroup(next, tab.id, sideGroup.id)
		: splitGroup(next, tab.id, mainGroup.id, 'right');
}

export function openTabBackgroundInSidePanel(state: PanelTabs, tab: PanelTab): PanelTabs {
	const mainGroup = state.groups.find((group) => group.tabIds.includes(mainChatTabId));
	if (!mainGroup) return openTabInSidePanel(state, tab);
	const sideGroup =
		state.groups.find(
			(group) => group.id === state.activeGroupId && group.id !== mainGroup.id && !!group.activeId
		) ?? state.groups.find((group) => group.id !== mainGroup.id && !!group.activeId);
	if (!sideGroup) return openTabInSidePanel(state, tab);

	if (state.tabs.some((item) => item.id === tab.id)) {
		if (mainGroup.tabIds.includes(tab.id)) {
			return {
				...state,
				groups: state.groups.map((group) => {
					if (group.id === mainGroup.id) {
						const tabIds = group.tabIds.filter((id) => id !== tab.id);
						return {
							...group,
							tabIds,
							activeId: group.activeId === tab.id ? mainChatTabId : group.activeId
						};
					}
					if (group.id === sideGroup.id && !group.tabIds.includes(tab.id)) {
						return { ...group, tabIds: [...group.tabIds, tab.id] };
					}
					return group;
				})
			};
		}
		return state;
	}

	return {
		...state,
		tabs: [...state.tabs, tab],
		groups: state.groups.map((group) =>
			group.id === sideGroup.id ? { ...group, tabIds: [...group.tabIds, tab.id] } : group
		)
	};
}

export function resizeSplit(layout: PanelLayout, id: string, ratio: number): PanelLayout {
	if (layout.type === 'group') return layout;
	if (layout.id === id) return { ...layout, ratio: Math.max(0.2, Math.min(0.8, ratio)) };
	return {
		...layout,
		first: resizeSplit(layout.first, id, ratio),
		second: resizeSplit(layout.second, id, ratio)
	};
}

export function panelPositions(layout: PanelLayout): {
	groups: Record<string, PanelRect>;
	dividers: PanelDivider[];
} {
	const groups: Record<string, PanelRect> = {};
	const dividers: PanelDivider[] = [];
	const visit = (node: PanelLayout, rect: PanelRect) => {
		if (node.type === 'group') {
			groups[node.groupId] = rect;
			return;
		}
		dividers.push({ ...rect, id: node.id, direction: node.direction, ratio: node.ratio });
		if (node.direction === 'horizontal') {
			visit(node.first, { ...rect, width: rect.width * node.ratio });
			visit(node.second, {
				...rect,
				left: rect.left + rect.width * node.ratio,
				width: rect.width * (1 - node.ratio)
			});
		} else {
			visit(node.first, { ...rect, height: rect.height * node.ratio });
			visit(node.second, {
				...rect,
				top: rect.top + rect.height * node.ratio,
				height: rect.height * (1 - node.ratio)
			});
		}
	};
	visit(layout, { left: 0, top: 0, width: 1, height: 1 });
	return { groups, dividers };
}

export function findEchoDesktopTab(tabs: PanelTab[], deviceId?: string): PanelTab | undefined {
	if (deviceId) {
		return tabs.find((tab) => tab.kind === 'echo-desktop' && tab.desktopDeviceId === deviceId);
	}
	return tabs.find((tab) => tab.kind === 'echo-desktop');
}

export function findUnassignedEchoDesktopTab(tabs: PanelTab[]): PanelTab | undefined {
	return tabs.find((tab) => tab.kind === 'echo-desktop' && !tab.desktopDeviceId);
}

export function getOpenEchoDesktopDeviceIds(tabs: PanelTab[], excludeTabId?: string): string[] {
	const seen = new Set<string>();
	for (const tab of tabs) {
		if (tab.kind !== 'echo-desktop') continue;
		if (excludeTabId && tab.id === excludeTabId) continue;
		if (tab.desktopDeviceId) {
			seen.add(tab.desktopDeviceId);
		}
	}
	return Array.from(seen);
}

export function deduplicateEchoDesktopTabs(state: PanelTabs): PanelTabs {
	let next = state;
	const seenDeviceIds = new Set<string>();
	let seenUnassigned = false;
	for (const tab of state.tabs) {
		if (tab.kind !== 'echo-desktop') continue;
		const deviceId = tab.desktopDeviceId;
		if (deviceId) {
			if (seenDeviceIds.has(deviceId)) {
				next = removeTab(next, tab.id);
			} else {
				seenDeviceIds.add(deviceId);
			}
		} else if (seenUnassigned) {
			next = removeTab(next, tab.id);
		} else {
			seenUnassigned = true;
		}
	}
	return next;
}

// Retains only the 8 ECHO tabs + chat, preview, voice; purges comments, echo-vault, files, file, desktop, browser, side.
export function stripObsoleteEchoTabs(panels: PanelTabs): PanelTabs {
	let cleaned = panels;
	for (const tab of panels.tabs) {
		if (!ALLOWED_KIND_SET.has(tab.kind as string)) {
			cleaned = removeTab(cleaned, tab.id);
		}
	}
	return deduplicateEchoDesktopTabs(cleaned);
}
