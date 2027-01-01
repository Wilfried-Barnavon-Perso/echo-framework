// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export type SearchOperator = 'tag' | 'folder' | 'pinned' | 'shared' | 'archived';

export const SEARCH_OPERATORS: readonly SearchOperator[] = [
	'tag',
	'folder',
	'pinned',
	'shared',
	'archived'
] as const;

export interface ParsedSearchQuery {
	text: string;
	tags: string[];
	folders: string[];
	pinned?: boolean;
	shared?: boolean;
	archived?: boolean;
}

export interface SearchSuggestion {
	token: string;
	operator: SearchOperator;
	value: string;
	label: string;
}

const TOKEN_RE = /([a-z]+):(?:"([^"]*)"|(\S+))/gi;
const TRUE_VALUES = new Set(['true', '1', 'yes', 'oui']);
const FALSE_VALUES = new Set(['false', '0', 'no', 'non']);

function parseBooleanToken(raw: string): boolean | undefined {
	const lowered = raw.toLowerCase();
	if (TRUE_VALUES.has(lowered)) return true;
	if (FALSE_VALUES.has(lowered)) return false;
	return undefined;
}

export function parseSearchQuery(rawQuery: string): ParsedSearchQuery {
	const parsed: ParsedSearchQuery = {
		text: '',
		tags: [],
		folders: []
	};
	if (!rawQuery) return parsed;

	const stripped = rawQuery.replace(TOKEN_RE, (full, rawKey: string, quoted?: string, plain?: string) => {
		const key = rawKey.toLowerCase();
		const value = (quoted ?? plain ?? '').trim();
		if (!(SEARCH_OPERATORS as readonly string[]).includes(key)) {
			return full;
		}
		if (key === 'tag' && value) {
			parsed.tags.push(value);
			return ' ';
		}
		if (key === 'folder' && value) {
			parsed.folders.push(value);
			return ' ';
		}
		if (key === 'pinned') {
			const boolVal = parseBooleanToken(value);
			if (boolVal !== undefined) {
				parsed.pinned = boolVal;
				return ' ';
			}
		}
		if (key === 'shared') {
			const boolVal = parseBooleanToken(value);
			if (boolVal !== undefined) {
				parsed.shared = boolVal;
				return ' ';
			}
		}
		if (key === 'archived') {
			const boolVal = parseBooleanToken(value);
			if (boolVal !== undefined) {
				parsed.archived = boolVal;
				return ' ';
			}
		}
		return full;
	});

	parsed.text = stripped.replace(/\s+/g, ' ').trim();
	return parsed;
}

export function getSearchSuggestions(
	rawQuery: string,
	context: { tags?: string[]; folders?: string[] } = {}
): SearchSuggestion[] {
	const trailing = (rawQuery.split(/\s+/).pop() ?? '').trim();
	const lower = trailing.toLowerCase();
	const suggestions: SearchSuggestion[] = [];

	if (!lower.includes(':')) {
		for (const op of SEARCH_OPERATORS) {
			if (!lower || op.startsWith(lower)) {
				const token = `${op}:`;
				suggestions.push({ token, operator: op, value: '', label: token });
			}
		}
		return suggestions;
	}

	const [opRaw, ...rest] = trailing.split(':');
	const op = opRaw.toLowerCase() as SearchOperator;
	if (!(SEARCH_OPERATORS as readonly string[]).includes(op)) {
		return [];
	}
	const partial = rest.join(':').replace(/^"/, '').toLowerCase();

	if (op === 'tag') {
		for (const name of context.tags ?? []) {
			if (!partial || name.toLowerCase().includes(partial)) {
				const value = /\s/.test(name) ? `"${name}"` : name;
				suggestions.push({ token: `tag:${value}`, operator: op, value: name, label: name });
			}
		}
		return suggestions;
	}

	if (op === 'folder') {
		for (const name of context.folders ?? []) {
			if (!partial || name.toLowerCase().includes(partial)) {
				const value = /\s/.test(name) ? `"${name}"` : name;
				suggestions.push({ token: `folder:${value}`, operator: op, value: name, label: name });
			}
		}
		return suggestions;
	}

	for (const val of ['true', 'false']) {
		if (!partial || val.startsWith(partial)) {
			suggestions.push({ token: `${op}:${val}`, operator: op, value: val, label: `${op}:${val}` });
		}
	}
	return suggestions;
}
