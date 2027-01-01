// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.2

import { get, writable } from 'svelte/store';
import { getChatList, getPinnedChatList } from '$lib/apis/chats';
import type { ChatListItem } from '$lib/types';

export const chatActiveStates = writable<Record<string, boolean>>({});
export const chatPendingApprovalStates = writable<Record<string, boolean>>({});

const chatsStore = writable<ChatListItem[] | null>(null);
const pinnedChatsStore = writable<ChatListItem[]>([]);

export const chats = { subscribe: chatsStore.subscribe };
export const pinnedChats = { subscribe: pinnedChatsStore.subscribe };

let currentPage = 1;
let requestGeneration = 0;
let allLoaded = false;

type FolderChatActiveHandler = (
	id: string,
	active: boolean,
	pendingApproval: boolean
) => boolean;
const folderChatActiveHandlers = new Set<FolderChatActiveHandler>();

export const registerFolderChatActiveHandler = (
	handler: FolderChatActiveHandler
): (() => void) => {
	folderChatActiveHandlers.add(handler);
	return () => {
		folderChatActiveHandlers.delete(handler);
	};
};

export const refreshChatList = async (
	token = '',
	options: { refreshPinned?: boolean; clearPinned?: boolean } = {}
): Promise<{ accepted: boolean; allLoaded: boolean }> => {
	const generation = ++requestGeneration;
	const [nextChats, nextPinned] = await Promise.all([
		getChatList(token, 1),
		options.refreshPinned && !options.clearPinned
			? getPinnedChatList(token)
			: Promise.resolve(undefined)
	]);
	if (generation !== requestGeneration) {
		return { accepted: false, allLoaded };
	}
	currentPage = 1;
	allLoaded = nextChats.length === 0;
	chatsStore.set(nextChats);
	if (options.clearPinned) {
		pinnedChatsStore.set([]);
	} else if (options.refreshPinned) {
		pinnedChatsStore.set(nextPinned ?? []);
	}
	return { accepted: true, allLoaded };
};

export const loadNextChatListPage = async (token = ''): Promise<ChatListItem[]> => {
	if (allLoaded) return [];
	const generation = requestGeneration;
	const nextPage = currentPage + 1;
	const items = await getChatList(token, nextPage);
	if (generation !== requestGeneration) return [];
	currentPage = nextPage;
	allLoaded = items.length === 0;
	const existing = new Set((get(chatsStore) ?? []).map((c) => c.id));
	chatsStore.update((curr) => [...(curr ?? []), ...items.filter((c) => !existing.has(c.id))]);
	return items;
};

export const setChatActive = (
	id: string,
	active: boolean,
	pendingApproval = false
): boolean => {
	chatActiveStates.update((m) => ({ ...m, [id]: active }));
	chatPendingApprovalStates.update((m) => ({ ...m, [id]: pendingApproval }));
	let found = false;
	const patch = (chat: ChatListItem) => {
		if (chat.id !== id) return chat;
		found = true;
		return { ...chat, active, pending_approval: pendingApproval };
	};
	chatsStore.update((items) => (items ? items.map(patch) : items));
	pinnedChatsStore.update((items) => items.map(patch));
	for (const handler of folderChatActiveHandlers) {
		if (handler(id, active, pendingApproval)) found = true;
	}
	return found;
};

export const setChatPendingApproval = (
	id: string,
	pendingApproval: boolean,
	activeFromServer?: boolean
): boolean => {
	const currentActive = get(chatActiveStates)[id] ?? false;
	const resolvedActive =
		pendingApproval || (typeof activeFromServer === 'boolean' ? activeFromServer : currentActive);
	return setChatActive(id, resolvedActive, pendingApproval);
};

export const setChatPin = (id: string, pinned: boolean): void => {
	const patch = (chat: ChatListItem) => (chat.id === id ? { ...chat, pinned } : chat);
	chatsStore.update((items) => (items ? items.map(patch) : items));
	if (!pinned) {
		pinnedChatsStore.update((items) => items.filter((chat) => chat.id !== id));
	}
};

export const setChatReadAt = (id: string, lastReadAt: number): boolean => {
	let found = false;
	const patch = (chat: ChatListItem) => {
		if (chat.id !== id) return chat;
		found = true;
		return { ...chat, last_read_at: lastReadAt };
	};
	chatsStore.update((items) => (items ? items.map(patch) : items));
	pinnedChatsStore.update((items) => items.map(patch));
	return found;
};

export const resetChatListState = (): void => {
	requestGeneration += 1;
	currentPage = 1;
	allLoaded = false;
	chatActiveStates.set({});
	chatPendingApprovalStates.set({});
	chatsStore.set(null);
	pinnedChatsStore.set([]);
};
