// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { derived, writable } from 'svelte/store';
import {
	echoPendingInteractions,
	onEchoWmConnected,
	subscribeEchoChatTasks,
	subscribeEchoWmEvents,
	type EchoPendingInteraction,
	type EchoWmConnectedInfo,
	type EchoWmInboundFrame
} from '$lib/stores/echo';

export interface QueuedChatRequest {
	id: string;
	content: string;
	files?: Array<Record<string, any>>;
	createdAt: number;
	sending?: boolean;
	error?: string;
}

export interface ChatPresenceEntry {
	user_id?: string;
	name?: string;
	typing?: boolean;
	[key: string]: unknown;
}

export const chatRequestQueues = writable<Record<string, QueuedChatRequest[]>>({});
export const chatTasksMap = writable<Record<string, Array<Record<string, any>>>>({});
export const browserInteractions = writable<Record<string, EchoPendingInteraction[]>>({});
export const chatPresenceMap = writable<Record<string, ChatPresenceEntry[]>>({});
export const chatActiveMap = writable<Record<string, boolean>>({});

subscribeEchoChatTasks((cid, tasks) => {
	if (!cid) return;
	chatTasksMap.update((all) => ({ ...all, [cid]: Array.isArray(tasks) ? tasks : [] }));
});

export function activeBrowserInteractions(targetChatId: string) {
	return derived([echoPendingInteractions, browserInteractions], ([$wm, $local]) => [
		...($wm[targetChatId] ?? []),
		...($local[targetChatId] ?? [])
	]);
}

export function enqueueChatRequest(targetChatId: string, request: QueuedChatRequest): void {
	if (!targetChatId) return;
	chatRequestQueues.update((all) => ({
		...all,
		[targetChatId]: [...(all[targetChatId] ?? []), request]
	}));
}

export function dequeueChatBatch(targetChatId: string, count = 1): QueuedChatRequest[] {
	let taken: QueuedChatRequest[] = [];
	chatRequestQueues.update((all) => {
		const list = all[targetChatId] ?? [];
		if (list.length === 0) return all;
		taken = list.slice(0, Math.max(1, count));
		const rest = list.slice(taken.length);
		const next = { ...all };
		if (rest.length === 0) delete next[targetChatId];
		else next[targetChatId] = rest;
		return next;
	});
	return taken;
}

export function removeQueuedRequest(targetChatId: string, requestId: string): void {
	if (!targetChatId || !requestId) return;
	chatRequestQueues.update((all) => {
		const list = all[targetChatId];
		if (!list) return all;
		const filtered = list.filter((item) => item.id !== requestId);
		const next = { ...all };
		if (filtered.length === 0) delete next[targetChatId];
		else next[targetChatId] = filtered;
		return next;
	});
}

export function pushBrowserInteraction(interaction: EchoPendingInteraction): void {
	if (!interaction?.chatId || !interaction?.id) return;
	browserInteractions.update((all) => {
		const list = all[interaction.chatId] ?? [];
		const idx = list.findIndex((i) => i.id === interaction.id);
		const updated = idx >= 0 ? list.map((i, k) => (k === idx ? interaction : i)) : [...list, interaction];
		return { ...all, [interaction.chatId]: updated };
	});
}

export function removeBrowserInteraction(targetChatId: string, interactionId: string): void {
	if (!targetChatId || !interactionId) return;
	browserInteractions.update((all) => {
		const list = all[targetChatId];
		if (!list) return all;
		const filtered = list.filter((i) => i.id !== interactionId);
		const next = { ...all };
		if (filtered.length === 0) delete next[targetChatId];
		else next[targetChatId] = filtered;
		return next;
	});
}

export interface TurnDeltaEvent {
	chatId: string;
	messageId: string;
	content?: string;
	output?: Array<Record<string, any>>;
	usage?: Record<string, any>;
	done?: boolean;
}

export interface TurnStatusEvent {
	chatId: string;
	messageId: string;
	kind: 'major' | 'error' | 'running' | 'running_clear' | string;
	description?: string;
	data?: Record<string, any>;
}

export interface TurnMetaEvent {
	chatId: string;
	messageId: string;
	kind: string;
	data: Record<string, any>;
}

export interface ChatTurnWsBridgeCallbacks {
	onDelta?: (event: TurnDeltaEvent) => void;
	onStatus?: (event: TurnStatusEvent) => void;
	onMeta?: (event: TurnMetaEvent) => void;
	onActive?: (active: boolean, frame: EchoWmInboundFrame) => void;
	onPresence?: (entries: ChatPresenceEntry[], frame: EchoWmInboundFrame) => void;
	onReconnect?: (info: EchoWmConnectedInfo) => void;
}

const TURN_META_KEYS = [
	'files',
	'embeds',
	'source',
	'citation',
	'follow_ups',
	'title',
	'tags',
	'outlet',
	'messages',
	'list',
	'reload',
	'error',
	'cancel',
	'code_execution',
	'voice'
] as const;

export function createChatTurnWsBridge(
	targetChatId: string,
	callbacks: ChatTurnWsBridgeCallbacks
): () => void {
	const unsubEvents = subscribeEchoWmEvents((frame) => {
		const frameChatId = typeof frame.chat_id === 'string' ? frame.chat_id : '';
		if (frameChatId && frameChatId !== targetChatId) return;

		if (frame.type === 'echo_turn_delta') {
			callbacks.onDelta?.({
				chatId: frameChatId || targetChatId,
				messageId: String(frame.message_id ?? ''),
				content: typeof frame.content === 'string' ? frame.content : undefined,
				output: Array.isArray(frame.output) ? (frame.output as Array<Record<string, any>>) : undefined,
				usage: frame.usage && typeof frame.usage === 'object' ? (frame.usage as Record<string, any>) : undefined,
				done: typeof frame.done === 'boolean' ? frame.done : undefined
			});
			return;
		}

		if (frame.type === 'echo_turn_status') {
			const data = frame.data && typeof frame.data === 'object' ? (frame.data as Record<string, any>) : frame;
			const kind = String(frame.kind ?? data.kind ?? 'major');
			callbacks.onStatus?.({
				chatId: frameChatId || targetChatId,
				messageId: String(frame.message_id ?? ''),
				kind,
				description: typeof (frame.description ?? data.description) === 'string' ? String(frame.description ?? data.description) : undefined,
				data
			});
			return;
		}

		if (frame.type === 'echo_turn_meta') {
			const metaKind = String(frame.meta_type ?? frame.kind ?? '');
			const payload =
				frame.data && typeof frame.data === 'object'
					? (frame.data as Record<string, any>)
					: (frame as Record<string, any>);
			if (metaKind && TURN_META_KEYS.includes(metaKind as (typeof TURN_META_KEYS)[number])) {
				callbacks.onMeta?.({
					chatId: frameChatId || targetChatId,
					messageId: String(frame.message_id ?? ''),
					kind: metaKind,
					data: payload
				});
			} else {
				for (const key of TURN_META_KEYS) {
					if (key in payload) {
						callbacks.onMeta?.({
							chatId: frameChatId || targetChatId,
							messageId: String(frame.message_id ?? ''),
							kind: key,
							data: payload
						});
					}
				}
			}
			return;
		}

		if (frame.type === 'echo_chat_active') {
			const active = Boolean(frame.active);
			const cid = frameChatId || targetChatId;
			chatActiveMap.update((all) => ({ ...all, [cid]: active }));
			callbacks.onActive?.(active, frame);
			return;
		}

		if (frame.type === 'echo_chat_presence') {
			const entries = Array.isArray(frame.users ?? frame.presence)
				? ((frame.users ?? frame.presence) as ChatPresenceEntry[])
				: [];
			const cid = frameChatId || targetChatId;
			chatPresenceMap.update((all) => ({ ...all, [cid]: entries }));
			callbacks.onPresence?.(entries, frame);
		}
	});

	const unsubConnected = onEchoWmConnected((info) => {
		callbacks.onReconnect?.(info);
	});

	return () => {
		unsubEvents();
		unsubConnected();
	};
}
