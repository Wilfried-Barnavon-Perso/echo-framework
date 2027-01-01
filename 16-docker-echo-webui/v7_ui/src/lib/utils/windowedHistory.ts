// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export interface ChatMessageNode {
	id: string;
	parentId?: string | null;
	childrenIds?: string[];
	role?: string;
	content?: string;
	output?: Array<Record<string, any>>;
	timestamp?: number;
	done?: boolean;
	user_id?: string;
	_echoLazyDetails?: boolean;
	[key: string]: any;
}

export interface ChatHistory {
	messages: Record<string, ChatMessageNode>;
	currentId: string | null;
}

export interface TreeIndexNode {
	parentId?: string | null;
	childrenIds?: string[];
	role?: string;
	[key: string]: any;
}

export type TreeIndex = Record<string, TreeIndexNode>;

export interface WindowSlice {
	messages?: Record<string, ChatMessageNode>;
	tree_index?: TreeIndex | null;
	has_older?: boolean;
	oldest_loaded_id?: string | null;
}

export interface PendingAskUser {
	messageId: string;
	callId: string;
	questions: Array<Record<string, any>>;
	allowOther: boolean;
	timeoutMs: number | null;
}

const MAX_ASK_USER_ANCESTORS = 12;

export function sanitizeHistory(history: ChatHistory | null | undefined, treeIndex: TreeIndex | null = null): void {
	if (!history?.messages || typeof history.messages !== 'object') return;
	for (const [id, msg] of Object.entries(history.messages)) {
		if (!msg || typeof msg !== 'object') {
			delete history.messages[id];
		}
	}
	for (const [id, msg] of Object.entries(history.messages)) {
		if (msg.id !== id) msg.id = id;
		if (!Array.isArray(msg.childrenIds)) msg.childrenIds = [];
	}
	const parentByChildId: Record<string, string> = {};
	for (const [id, msg] of Object.entries(history.messages)) {
		for (const childId of msg.childrenIds ?? []) {
			parentByChildId[childId] = id;
		}
	}
	const current = history.currentId ? history.messages[history.currentId] : undefined;
	if (!current?.id || !current?.role) {
		let latestLeafId: string | null = null;
		let latestTimestamp = -1;
		for (const [id, msg] of Object.entries(history.messages)) {
			if ((msg.childrenIds?.length ?? 0) === 0 && Number(msg.timestamp ?? 0) > latestTimestamp) {
				latestLeafId = id;
				latestTimestamp = Number(msg.timestamp ?? 0);
			}
		}
		history.currentId = latestLeafId ?? Object.keys(history.messages)[0] ?? null;
	}
	for (const [id, msg] of Object.entries(history.messages)) {
		if (msg.role && msg.parentId !== undefined) continue;
		if (msg.parentId === undefined) {
			msg.parentId = parentByChildId[id] ?? treeIndex?.[id]?.parentId ?? null;
		}
		if (!msg.role) {
			const parent = msg.parentId ? (history.messages[msg.parentId] ?? treeIndex?.[msg.parentId]) : null;
			msg.role =
				parent?.role === 'user'
					? 'assistant'
					: parent?.role === 'assistant'
						? 'user'
						: msg.model || msg.usage || msg.done !== undefined
							? 'assistant'
							: 'user';
		}
	}
	for (const msg of Object.values(history.messages)) {
		msg.childrenIds = (msg.childrenIds ?? []).filter((cid) => Boolean(history.messages[cid] || treeIndex?.[cid]));
	}
}

export function getBranchSiblingIds(
	history: ChatHistory | null | undefined,
	treeIndex: TreeIndex | null,
	messageId: string
): string[] {
	if (!history?.messages || !messageId) return [];
	const node = history.messages[messageId] ?? treeIndex?.[messageId];
	if (!node) return [messageId];
	const parentId = node.parentId ?? null;
	if (parentId === null) {
		const source = treeIndex && Object.keys(treeIndex).length > 0 ? treeIndex : history.messages;
		const roots = Object.keys(source).filter((id) => (source[id]?.parentId ?? null) === null);
		return roots.includes(messageId) ? roots : [...roots, messageId];
	}
	const parentChildren = Array.isArray(treeIndex?.[parentId]?.childrenIds)
		? treeIndex![parentId].childrenIds!
		: Array.isArray(history.messages[parentId]?.childrenIds)
			? history.messages[parentId].childrenIds!
			: [];
	const localChildren = Array.isArray(history.messages[parentId]?.childrenIds)
		? history.messages[parentId].childrenIds!
		: [];
	const merged = [...parentChildren];
	for (const cid of localChildren) {
		if (!merged.includes(cid)) merged.push(cid);
	}
	if (!merged.includes(messageId)) merged.push(messageId);
	return merged.filter((cid) => Boolean(history.messages[cid] || treeIndex?.[cid]));
}

export function getDeepestChildId(history: ChatHistory | null | undefined, messageId: string | null): string | null {
	if (!history?.messages) return messageId;
	let deepestId = messageId;
	const visited = new Set<string | null>([deepestId]);
	let childrenIds =
		deepestId === null
			? Object.keys(history.messages).filter((id) => (history.messages[id]?.parentId ?? null) === null)
			: (history.messages[deepestId]?.childrenIds ?? []);
	while (childrenIds.length > 0) {
		const childId = [...childrenIds].reverse().find((cid) => Boolean(history.messages[cid]));
		if (!childId || visited.has(childId)) break;
		visited.add(childId);
		deepestId = childId;
		childrenIds = history.messages[deepestId]?.childrenIds ?? [];
	}
	return deepestId;
}

export function getDeepestTreeChildId(
	history: ChatHistory | null | undefined,
	treeIndex: TreeIndex | null,
	messageId: string | null
): string | null {
	const getNode = (id: string) => history?.messages?.[id] ?? treeIndex?.[id];
	const getChildren = (id: string): string[] => {
		const treeChildren = Array.isArray(treeIndex?.[id]?.childrenIds) ? treeIndex![id].childrenIds! : [];
		const localChildren = Array.isArray(history?.messages?.[id]?.childrenIds)
			? history!.messages[id].childrenIds!
			: [];
		const merged = [...treeChildren];
		for (const cid of localChildren) {
			if (!merged.includes(cid)) merged.push(cid);
		}
		return merged;
	};
	let cursor = messageId;
	const visited = new Set<string | null>([cursor]);
	let childrenIds =
		cursor === null
			? Object.keys(treeIndex ?? history?.messages ?? {}).filter((id) => (getNode(id)?.parentId ?? null) === null)
			: getChildren(cursor);
	while (childrenIds.length > 0) {
		const childId = [...childrenIds].reverse().find((cid) => Boolean(getNode(cid)));
		if (!childId || visited.has(childId)) break;
		visited.add(childId);
		cursor = childId;
		childrenIds = getChildren(cursor);
	}
	return cursor;
}

export function appendChildToWindowedHistory(
	history: ChatHistory,
	treeIndex: TreeIndex | null,
	parentId: string | null,
	message: ChatMessageNode
): { history: ChatHistory; treeIndex: TreeIndex | null } {
	const id = message.id;
	const nextMessages: Record<string, ChatMessageNode> = {
		...history.messages,
		[id]: { ...message, parentId, childrenIds: Array.isArray(message.childrenIds) ? [...message.childrenIds] : [] }
	};
	if (parentId && nextMessages[parentId]) {
		const prevChildren = Array.isArray(nextMessages[parentId].childrenIds) ? nextMessages[parentId].childrenIds! : [];
		if (!prevChildren.includes(id)) {
			nextMessages[parentId] = { ...nextMessages[parentId], childrenIds: [...prevChildren, id] };
		}
	}
	let nextTreeIndex = treeIndex;
	if (treeIndex) {
		nextTreeIndex = {
			...treeIndex,
			[id]: { parentId, childrenIds: [...(nextMessages[id].childrenIds ?? [])], role: message.role }
		};
		if (parentId && nextTreeIndex[parentId]) {
			const prev = Array.isArray(nextTreeIndex[parentId].childrenIds) ? nextTreeIndex[parentId].childrenIds! : [];
			if (!prev.includes(id)) {
				nextTreeIndex[parentId] = { ...nextTreeIndex[parentId], childrenIds: [...prev, id] };
			}
		}
	}
	return {
		history: { messages: nextMessages, currentId: id },
		treeIndex: nextTreeIndex
	};
}

export function deleteMessageFromHistory(
	history: ChatHistory,
	treeIndex: TreeIndex | null,
	messageId: string
): { history: ChatHistory; treeIndex: TreeIndex | null } {
	const target = history.messages[messageId];
	if (!target) return { history, treeIndex };
	const parentId = target.parentId ?? null;
	const grandchildren = [...(target.childrenIds ?? [])].filter((cid) => cid !== messageId);
	const nextMessages: Record<string, ChatMessageNode> = { ...history.messages };
	delete nextMessages[messageId];

	if (parentId && nextMessages[parentId]) {
		const prev = (nextMessages[parentId].childrenIds ?? []).filter((cid) => cid !== messageId);
		const merged = [...prev];
		for (const gc of grandchildren) {
			if (!merged.includes(gc)) merged.push(gc);
		}
		nextMessages[parentId] = { ...nextMessages[parentId], childrenIds: merged };
	}
	for (const gc of grandchildren) {
		if (nextMessages[gc]) {
			nextMessages[gc] = { ...nextMessages[gc], parentId };
		}
	}

	let nextTreeIndex = treeIndex ? { ...treeIndex } : null;
	if (nextTreeIndex) {
		delete nextTreeIndex[messageId];
		if (parentId && nextTreeIndex[parentId]) {
			const prev = (nextTreeIndex[parentId].childrenIds ?? []).filter((cid) => cid !== messageId);
			for (const gc of grandchildren) {
				if (!prev.includes(gc)) prev.push(gc);
			}
			nextTreeIndex[parentId] = { ...nextTreeIndex[parentId], childrenIds: prev };
		}
		for (const gc of grandchildren) {
			if (nextTreeIndex[gc]) nextTreeIndex[gc] = { ...nextTreeIndex[gc], parentId };
		}
	}

	const nextHistory: ChatHistory = {
		messages: nextMessages,
		currentId: history.currentId === messageId ? (grandchildren[grandchildren.length - 1] ?? parentId) : history.currentId
	};
	sanitizeHistory(nextHistory, nextTreeIndex);
	return { history: nextHistory, treeIndex: nextTreeIndex };
}

export function mergeWindowSlice(
	history: ChatHistory,
	treeIndex: TreeIndex | null,
	slice: WindowSlice
): { history: ChatHistory; treeIndex: TreeIndex | null } {
	const nextMessages: Record<string, ChatMessageNode> = { ...history.messages };
	for (const [id, msg] of Object.entries(slice.messages ?? {})) {
		const existing = nextMessages[id];
		nextMessages[id] = existing && !existing._echoLazyDetails && msg._echoLazyDetails ? existing : { ...msg, id };
	}
	const nextTreeIndex =
		slice.tree_index && typeof slice.tree_index === 'object'
			? { ...(treeIndex ?? {}), ...slice.tree_index }
			: treeIndex;
	const nextHistory: ChatHistory = { messages: nextMessages, currentId: history.currentId };
	sanitizeHistory(nextHistory, nextTreeIndex);
	return { history: nextHistory, treeIndex: nextTreeIndex };
}

export function mergeFullMessageDetails(
	history: ChatHistory,
	details: Record<string, ChatMessageNode> | null | undefined
): ChatHistory {
	if (!details || typeof details !== 'object') return history;
	const nextMessages = { ...history.messages };
	for (const [id, fullMsg] of Object.entries(details)) {
		if (!fullMsg || typeof fullMsg !== 'object') continue;
		const existing = nextMessages[id] ?? {};
		nextMessages[id] = { ...existing, ...fullMsg, id, _echoLazyDetails: false };
	}
	return { ...history, messages: nextMessages };
}

function extractAskUserFromMessage(message: ChatMessageNode): PendingAskUser | null {
	const output = Array.isArray(message.output) ? message.output : [];
	for (const item of output) {
		if (
			item?.type === 'function_call' &&
			item?.name === 'ask_user' &&
			(item?.status === 'pending' || item?.status === 'in_progress')
		) {
			let args: Record<string, any> = {};
			if (typeof item.arguments === 'string') {
				try {
					args = JSON.parse(item.arguments || '{}');
				} catch {
					args = {};
				}
			} else if (item.arguments && typeof item.arguments === 'object') {
				args = item.arguments;
			}
			const questions = Array.isArray(args.questions) ? args.questions : [];
			if (questions.length === 0) continue;
			return {
				messageId: message.id,
				callId: String(item.call_id ?? item.id ?? ''),
				questions,
				allowOther: args.allow_other !== false,
				timeoutMs: typeof args.timeout_ms === 'number' && args.timeout_ms > 0 ? args.timeout_ms : null
			};
		}
	}
	return null;
}

export function findPendingAskUser(
	history: ChatHistory | null | undefined,
	currentUserId?: string | null,
	chatUserId?: string | null
): PendingAskUser | null {
	if (!history?.messages) return null;
	const belongsToUser = (msg: ChatMessageNode) =>
		!currentUserId || (msg.user_id ?? chatUserId ?? currentUserId) === currentUserId;
	if (history.currentId) {
		let cursor: string | null = history.currentId;
		let steps = 0;
		const visited = new Set<string>();
		while (cursor && !visited.has(cursor) && steps < MAX_ASK_USER_ANCESTORS) {
			visited.add(cursor);
			const msg: ChatMessageNode | undefined = history.messages[cursor];
			if (!msg) break;
			if (msg.role === 'assistant' && belongsToUser(msg)) {
				const pending = extractAskUserFromMessage(msg);
				if (pending) return pending;
			}
			cursor = msg.parentId ?? null;
			steps += 1;
		}
		return null;
	}
	for (const msg of Object.values(history.messages).reverse()) {
		if (!belongsToUser(msg)) continue;
		const pending = extractAskUserFromMessage(msg);
		if (pending) return pending;
	}
	return null;
}

export function extractBranchMessages(
	history: ChatHistory | null | undefined,
	leafId?: string | null
): ChatMessageNode[] {
	const map = history?.messages;
	const startId = leafId ?? history?.currentId;
	if (!map || !startId) return [];
	const list: ChatMessageNode[] = [];
	const visited = new Set<string>();
	let current: ChatMessageNode | undefined = map[startId];
	while (current && !visited.has(current.id)) {
		visited.add(current.id);
		list.push(current);
		current = current.parentId ? map[current.parentId] : undefined;
	}
	return list.reverse();
}
