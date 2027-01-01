// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { browser } from '$app/environment';
import { v4 as uuidv4 } from 'uuid';
import { writable } from 'svelte/store';
import { fetchChatView, putChatView } from '$lib/apis/chatViews';
import { isSavedChatId } from '$lib/utils/chatId';
import {
	emptyTabs,
	removeTab,
	stripObsoleteEchoTabs,
	type ChatViewState,
	type PanelTab
} from '$lib/components/chat/ChatTabs/tabs';

export interface EditorDraft {
	baseText: string;
	editorJSON?: unknown;
	text: string;
	scrollTop: number;
	scrollLeft: number;
	dirty: boolean;
}

export interface ChatViewEntry {
	instanceId: string;
	userId: string;
	chatId: string | null;
	state: ChatViewState;
	drafts: Map<string, EditorDraft>;
	transient: Record<string, unknown>;
	pending: Map<string, Promise<void>>;
	revision: number;
	persistedRevision: number;
	loaded: boolean;
	persistent: boolean;
	promoting: boolean;
	error: string;
	sessionErrors: Record<string, string>;
	timer?: ReturnType<typeof setTimeout>;
	write?: Promise<void>;
	load?: Promise<void>;
}

const SAVE_DEBOUNCE_MS = 300;
const entries = new Map<string, ChatViewEntry>();
const entryKey = (userId: string, chatId: string) => JSON.stringify([userId, chatId]);

export const chatViewChanges = writable(0);
const notify = () => chatViewChanges.update((n) => n + 1);
let captureActive: (() => void) | undefined;

const resolveToken = (token?: string): string =>
	token ?? (typeof localStorage === 'undefined' ? '' : (localStorage.getItem('token') ?? ''));

export function serializeChatView(state: ChatViewState): ChatViewState {
	let panels = stripObsoleteEchoTabs(state.panels);
	for (const tab of panels.tabs) {
		if (
			tab.untitled ||
			tab.kind === 'voice' ||
			tab.kind === 'preview' ||
			(tab.kind === 'echo-side-chat' && !tab.sideChatId) ||
			(tab.kind === 'terminal' && !tab.sessionId)
		) {
			panels = removeTab(panels, tab.id);
		}
	}
	return {
		schemaVersion: 1,
		selectedTerminalId: state.selectedTerminalId,
		panels: {
			...panels,
			tabs: panels.tabs.map((tab) => ({
				id: tab.id,
				kind: tab.kind,
				label: tab.label,
				terminalId: tab.terminalId,
				terminalNumber: tab.terminalNumber,
				chatId: tab.chatId,
				sideChatNumber: tab.sideChatNumber,
				sideChatId: tab.sideChatId,
				path: tab.path,
				page: tab.page,
				sessionId: tab.sessionId,
				directory: tab.directory,
				terminalMode: tab.terminalMode,
				terminalAccountId: tab.terminalAccountId,
				terminalTarget: tab.terminalTarget,
				agentLocked: tab.agentLocked,
				desktopDeviceId: tab.desktopDeviceId
			}))
		}
	};
}

export function getChatViewState(
	userId: string,
	chatId: string | null,
	temporary = false
): ChatViewEntry {
	const existing = chatId ? entries.get(entryKey(userId, chatId)) : undefined;
	if (existing) return existing;
	const entry: ChatViewEntry = {
		instanceId: uuidv4(),
		userId,
		chatId,
		state: { schemaVersion: 1, selectedTerminalId: null, panels: emptyTabs() },
		drafts: new Map(),
		transient: {},
		pending: new Map(),
		revision: 0,
		persistedRevision: 0,
		loaded: !isSavedChatId(chatId) || temporary,
		persistent: isSavedChatId(chatId) && !temporary,
		promoting: false,
		error: '',
		sessionErrors: {}
	};
	entries.set(entryKey(userId, chatId || entry.instanceId), entry);
	return entry;
}

export async function loadChatView(entry: ChatViewEntry, token?: string): Promise<void> {
	if (!entry.persistent || !entry.chatId) return;
	if (entry.load) return entry.load;
	entry.load = (async () => {
		try {
			const result = await fetchChatView(resolveToken(token), entry.chatId!);
			if (result.state && result.state.schemaVersion !== 1) {
				throw new Error('Unsupported chat view version');
			}
			if (!entry.loaded && result.state) {
				entry.state = {
					...result.state,
					panels: stripObsoleteEchoTabs(result.state.panels),
					selectedTerminalId: result.state.selectedTerminalId || null
				};
			}
			entry.loaded = true;
			entry.error = '';
		} catch (error) {
			entry.error = String(error);
			throw error;
		} finally {
			entry.load = undefined;
			notify();
		}
	})();
	return entry.load;
}

export async function flushChatView(entry: ChatViewEntry, token?: string): Promise<void> {
	if (entry.timer) clearTimeout(entry.timer);
	if (!entry.loaded || !entry.persistent || entry.promoting || !entry.chatId) return;
	if (entry.write) return entry.write;
	if (entry.persistedRevision >= entry.revision) return;
	entry.write = (async () => {
		try {
			while (
				entry.persistedRevision < entry.revision &&
				entries.has(entryKey(entry.userId, entry.chatId!))
			) {
				const revision = entry.revision;
				const snapshot = structuredClone(serializeChatView(entry.state));
				await putChatView(resolveToken(token), entry.chatId!, snapshot);
				entry.persistedRevision = revision;
				entry.error = '';
			}
		} catch (error) {
			entry.error = String(error);
		} finally {
			entry.write = undefined;
			notify();
		}
	})();
	return entry.write;
}

export function saveChatViewState(
	entry: ChatViewEntry,
	state: ChatViewState = entry.state,
	immediate = false,
	token?: string
): void {
	entry.state = { ...state, schemaVersion: 1 };
	entry.revision += 1;
	if (entry.timer) clearTimeout(entry.timer);
	if (entry.loaded && entry.persistent && !entry.promoting) {
		entry.timer = setTimeout(() => void flushChatView(entry, token), immediate ? 0 : SAVE_DEBOUNCE_MS);
	}
	notify();
}

export function updateViewTab(
	entry: ChatViewEntry,
	id: string,
	values: Partial<PanelTab>
): void {
	if (!entry.state.panels.tabs.some((tab) => tab.id === id)) return;
	saveChatViewState(
		entry,
		{
			...entry.state,
			panels: {
				...entry.state.panels,
				tabs: entry.state.panels.tabs.map((tab) => (tab.id === id ? { ...tab, ...values } : tab))
			}
		},
		true
	);
}

export async function promoteChatView(
	entry: ChatViewEntry,
	chatId: string,
	bind: () => Promise<void>,
	temporary = false,
	token?: string
): Promise<void> {
	entry.promoting = true;
	await Promise.all(entry.pending.values());
	try {
		await bind();
		entries.delete(entryKey(entry.userId, entry.chatId || entry.instanceId));
		entry.chatId = chatId;
		entry.persistent = isSavedChatId(chatId) && !temporary;
		entries.set(entryKey(entry.userId, chatId), entry);
		entry.error = '';
		entry.promoting = false;
		saveChatViewState(entry, entry.state, true, token);
	} catch (error) {
		entry.promoting = false;
		entry.error = String(error);
		notify();
		throw error;
	}
}

export function registerChatViewCapture(capture: () => void): () => void {
	captureActive = capture;
	return () => {
		if (captureActive === capture) captureActive = undefined;
	};
}

export function hasChatViewDrafts(): boolean {
	captureActive?.();
	return [...entries.values()].some((entry) =>
		[...entry.drafts.values()].some((draft) => draft?.dirty)
	);
}

export function clearChatViews(): void {
	for (const entry of entries.values()) {
		if (entry.timer) clearTimeout(entry.timer);
	}
	entries.clear();
	captureActive = undefined;
	notify();
}

if (browser) {
	window.addEventListener('online', () => {
		for (const entry of entries.values()) void flushChatView(entry);
	});
	window.addEventListener('beforeunload', (event) => {
		if (hasChatViewDrafts()) {
			event.preventDefault();
			event.returnValue = '';
		}
	});
}
