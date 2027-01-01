// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.3

export const UUID_RE = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const SESSION_UUID_RE = /^[a-f0-9-]{36}$/i;

export const sleep = (ms: number): Promise<void> =>
	new Promise((resolve) => setTimeout(resolve, ms));

export const isValidSessionUuid = (value: string | null | undefined): boolean =>
	typeof value === 'string' && SESSION_UUID_RE.test(value.trim());

export const validateLoopbackRedirectUri = (uri: string | null | undefined): URL | null => {
	if (!uri || typeof uri !== 'string') return null;
	try {
		const parsed = new URL(uri);
		if (parsed.protocol !== 'http:' || parsed.hostname !== '127.0.0.1') {
			return null;
		}
		return parsed;
	} catch {
		return null;
	}
};

export const sanitizeRelativeRedirect = (value: string | null | undefined): string => {
	if (!value || typeof value !== 'string') return '/';
	const trimmed = value.trim();
	if (!trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.includes('\\')) {
		return '/';
	}
	return trimmed;
};

export const copyToClipboard = async (text: string): Promise<boolean> => {
	try {
		if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
			await navigator.clipboard.writeText(text);
			return true;
		}
	} catch {
		// Fallback textarea ci-dessous
	}
	if (typeof document === 'undefined') return false;
	const textarea = document.createElement('textarea');
	textarea.value = text;
	textarea.setAttribute('readonly', '');
	textarea.style.position = 'fixed';
	textarea.style.opacity = '0';
	document.body.appendChild(textarea);
	textarea.select();
	let ok = false;
	try {
		ok = document.execCommand('copy');
	} catch {
		ok = false;
	} finally {
		document.body.removeChild(textarea);
	}
	return ok;
};

export interface MessageNodeLike {
	id?: string;
	parentId?: string | null;
	childrenIds?: string[];
}

export const createMessagesList = <T = MessageNodeLike>(
	history: { messages?: Record<string, T>; currentId?: string | null } | null | undefined,
	messageId?: string | null
): T[] => {
	const messagesMap = history?.messages;
	const startId = messageId ?? history?.currentId;
	if (!messagesMap || !startId) return [];

	const list: T[] = [];
	const visited = new Set<string>();
	let currentId: string | null | undefined = startId;
	while (currentId && !visited.has(currentId)) {
		const current: T | undefined = messagesMap[currentId];
		if (!current) break;
		visited.add(currentId);
		list.push(current);
		currentId = (current as MessageNodeLike).parentId;
	}
	return list.reverse();
};
