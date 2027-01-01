// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { writable, type Writable } from 'svelte/store';
import type {
	Banner,
	ChatListItem,
	EchoHostConfig,
	EchoHostSettings,
	EchoHostUser,
	ModelItem,
	SovereignTheme,
	TagItem,
	ToolItem,
	WorkspaceSection
} from '$lib/types';

export type {
	EchoHostConfig,
	EchoHostSettings,
	EchoHostUser,
	WorkspaceSection
};

// 8 core stores consumed by Zone A (77 Apache 2.0 files).
export const chatId: Writable<string> = writable('');
export const showTabs: Writable<boolean | 'echo-side-chat' | 'voice'> = writable(false);
export const showOverview: Writable<boolean> = writable(false);
export const mobile: Writable<boolean> = writable(false);
export const user: Writable<EchoHostUser | null | undefined> = writable(undefined);
export const config: Writable<EchoHostConfig | undefined> = writable(undefined);
export const settings: Writable<EchoHostSettings> = writable({});
export const workspaceCounts: Writable<Record<WorkspaceSection, number | null>> = writable({
	prompts: null,
	skills: null,
	metaArtifacts: null,
	vault: null,
	desktop: null,
	archived: null
});

// Shell runtime stores.
export const models: Writable<ModelItem[]> = writable([]);
export const tools: Writable<ToolItem[]> = writable([]);
export const banners: Writable<Banner[]> = writable([]);
export const tags: Writable<TagItem[]> = writable([]);
export const chats: Writable<ChatListItem[] | null> = writable(null);
export const pinnedChats: Writable<ChatListItem[]> = writable([]);
export const theme: Writable<SovereignTheme> = writable('system');
export const showSidebar: Writable<boolean> = writable(true);
export const temporaryChatEnabled: Writable<boolean> = writable(false);
export const isAppReady: Writable<boolean> = writable(false);
