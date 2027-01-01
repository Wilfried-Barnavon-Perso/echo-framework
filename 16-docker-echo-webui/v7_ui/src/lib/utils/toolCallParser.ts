// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export interface DetailToken {
	summary?: string;
	text?: string;
	attributes?: {
		type?: string;
		id?: string;
		name?: string;
		display_label?: string;
		running_label?: string;
		done?: string;
		status?: string;
		duration?: string;
		embeds?: string;
		files?: string;
		arguments?: string;
		result?: string;
		[key: string]: unknown;
	};
}

export interface DetailGroupEntry {
	kind: 'single' | 'group';
	tokens: DetailToken[];
}

export interface StatusEntry {
	kind?: 'major' | 'error' | 'running' | 'running_clear' | string;
	description?: string;
	action?: string;
	done?: boolean;
	hidden?: boolean;
	queries?: string[];
	urls?: string[];
	items?: unknown[];
	count?: number;
	query?: string;
	[key: string]: unknown;
}

export interface FilteredStatusHistory {
	visibleEntries: StatusEntry[];
	majorEntries: StatusEntry[];
	errorEntries: StatusEntry[];
	runningEntry: StatusEntry | null;
	timelineEntries: StatusEntry[];
	headerStatus: StatusEntry | null;
	durableCount: number;
}

const MAX_JSON_UNWRAP_DEPTH = 12;

export function parseJSONString(raw: unknown): unknown {
	let value: unknown = raw;
	let depth = 0;
	while (typeof value === 'string' && depth < MAX_JSON_UNWRAP_DEPTH) {
		try {
			const parsed: unknown = JSON.parse(value);
			if (parsed === value) break;
			value = parsed;
			depth += 1;
		} catch {
			break;
		}
	}
	return value;
}

export function formatJSONString(raw: string): string {
	const parsed = parseJSONString(raw);
	if (typeof parsed === 'object' && parsed !== null) {
		try {
			return JSON.stringify(parsed, null, 2);
		} catch {
			return raw;
		}
	}
	return parsed === undefined || parsed === null ? raw : String(parsed);
}

export function parseArguments(raw: unknown): Record<string, unknown> | null {
	const parsed = parseJSONString(raw);
	if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) {
		return parsed as Record<string, unknown>;
	}
	return null;
}

export function isToolResultError(value: unknown): boolean {
	if (typeof value === 'string') {
		const text = value.trim().toLowerCase();
		if (
			text.startsWith('error:') ||
			text.startsWith('exception:') ||
			text.startsWith('traceback') ||
			text.startsWith('http error!')
		) {
			return true;
		}
	}
	const parsed = parseJSONString(value);
	if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
		return false;
	}
	const result = parsed as Record<string, unknown>;
	if (
		(typeof result.error === 'string' && result.error.trim().length > 0) ||
		(typeof result.error === 'object' && result.error !== null)
	) {
		return true;
	}
	const statusObj =
		typeof result.status === 'object' && result.status !== null
			? (result.status as Record<string, unknown>)
			: null;
	const status =
		typeof result.status === 'string'
			? result.status.trim().toLowerCase()
			: String(statusObj?.status ?? '').trim().toLowerCase();
	if (status === 'error' || status === 'failed') return true;
	return (
		(result.success === false || result.ok === false) &&
		((typeof result.message === 'string' && result.message.trim().length > 0) ||
			(typeof result.message === 'object' && result.message !== null))
	);
}

export function extractEchoErrorCode(value: unknown): string {
	const parsed = parseJSONString(value);
	if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return '';
	const result = parsed as Record<string, unknown>;
	if (typeof result.status === 'object' && result.status !== null) {
		const code = (result.status as Record<string, unknown>).error_code;
		if (code !== undefined && code !== null && String(code).trim()) {
			return String(code).trim();
		}
	}
	if (typeof result.error_code === 'string' && result.error_code.trim()) {
		return result.error_code.trim();
	}
	return '';
}

const GROUPABLE_DETAIL_TYPES = new Set(['tool_calls', 'reasoning', 'code_interpreter']);

export function groupConsecutiveDetails(tokens: DetailToken[]): DetailGroupEntry[] {
	const groups: DetailGroupEntry[] = [];
	let buffer: DetailToken[] = [];

	const flush = () => {
		if (buffer.length > 1) {
			groups.push({ kind: 'group', tokens: [...buffer] });
		} else if (buffer.length === 1) {
			groups.push({ kind: 'single', tokens: [buffer[0]] });
		}
		buffer = [];
	};

	for (const token of tokens) {
		if (!token) continue;
		const type = token.attributes?.type ?? '';
		if (GROUPABLE_DETAIL_TYPES.has(type)) {
			buffer.push(token);
		} else {
			flush();
			groups.push({ kind: 'single', tokens: [token] });
		}
	}
	flush();
	return groups;
}

export function filterVisibleStatusHistory(
	statusHistory: StatusEntry[] | null | undefined,
	messageDone = false
): FilteredStatusHistory {
	const source = Array.isArray(statusHistory) ? statusHistory : [];
	const visibleEntries: StatusEntry[] = [];

	for (const entry of source) {
		if (!entry || entry.hidden === true) continue;
		if (entry.kind === 'running_clear') {
			for (let i = visibleEntries.length - 1; i >= 0; i -= 1) {
				if (visibleEntries[i].kind === 'running') visibleEntries.splice(i, 1);
			}
			continue;
		}
		visibleEntries.push(entry);
	}

	const runningEntry = !messageDone
		? (visibleEntries.filter((s) => s.kind === 'running').at(-1) ?? null)
		: null;
	const majorEntries = visibleEntries.filter((s) => s.kind !== 'running' && s.kind !== 'error');
	const errorEntries = visibleEntries.filter((s) => s.kind === 'error');
	const durableCount = majorEntries.length + errorEntries.length;
	const timelineEntries = [...majorEntries, ...errorEntries, ...(runningEntry ? [runningEntry] : [])];
	const headerStatus = majorEntries.at(-1) ?? errorEntries.at(-1) ?? null;

	return {
		visibleEntries: messageDone ? visibleEntries.filter((s) => s.kind !== 'running') : visibleEntries,
		majorEntries,
		errorEntries,
		runningEntry,
		timelineEntries,
		headerStatus,
		durableCount
	};
}
