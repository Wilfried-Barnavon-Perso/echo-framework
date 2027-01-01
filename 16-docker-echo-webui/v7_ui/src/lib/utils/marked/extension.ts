// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, Token, TokenizerThis, Tokens } from 'marked';

export type DetailsAttributes = Record<string, string>;

export interface DetailsToken extends Tokens.Generic {
	type: 'details';
	raw: string;
	text: string;
	summary: string;
	attributes: DetailsAttributes;
	tokens: Token[];
}

export interface UnderlineToken extends Tokens.Generic {
	type: 'underline';
	raw: string;
	text: string;
	tokens: Token[];
}

const TRACKED_DETAILS_ATTRS = new Set([
	'type',
	'id',
	'name',
	'display_label',
	'running_label',
	'arguments',
	'result',
	'files',
	'embeds',
	'done',
	'status',
	'duration',
	'hidden'
]);

export function findMatchingClosingTag(src: string, openTag: string, closeTag: string): number {
	const lowerSrc = src.toLowerCase();
	const lowerOpen = openTag.toLowerCase();
	const lowerClose = closeTag.toLowerCase();
	let depth = 1;
	let index = openTag.length;

	while (index < src.length) {
		const nextOpen = lowerSrc.indexOf(lowerOpen, index);
		const nextClose = lowerSrc.indexOf(lowerClose, index);
		if (nextClose === -1) return -1;

		if (nextOpen !== -1 && nextOpen < nextClose) {
			const afterChar = src.charAt(nextOpen + lowerOpen.length);
			if (afterChar === '' || /[\s>/]/.test(afterChar)) {
				depth += 1;
			}
			index = nextOpen + lowerOpen.length;
		} else {
			depth -= 1;
			if (depth === 0) return nextClose;
			index = nextClose + lowerClose.length;
		}
	}
	return -1;
}

export function parseTagAttributes(attrString: string): DetailsAttributes {
	const attrs: DetailsAttributes = {};
	const attrRe = /([a-zA-Z0-9_-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
	let match: RegExpExecArray | null;
	while ((match = attrRe.exec(attrString)) !== null) {
		const key = match[1].toLowerCase();
		if (!TRACKED_DETAILS_ATTRS.has(key) && key !== 'open') continue;
		attrs[key] = match[2] ?? match[3] ?? match[4] ?? 'true';
	}
	return attrs;
}

function detailsExtension() {
	return {
		name: 'details',
		level: 'block' as const,
		start(src: string) {
			const match = src.match(/<details(?:\s|>)/i);
			return match ? match.index : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): DetailsToken | undefined {
			const openMatch = src.match(/^<details([^>]*)>/i);
			if (!openMatch) return undefined;

			const endIndex = findMatchingClosingTag(src, '<details', '</details>');
			if (endIndex === -1) return undefined;

			const raw = src.slice(0, endIndex + '</details>'.length);
			const attributes = parseTagAttributes(openMatch[1] || '');
			const inner = src.slice(openMatch[0].length, endIndex);

			let summary = '';
			let content = inner;
			const summaryMatch = inner.match(/^\s*<summary[^>]*>([\s\S]*?)<\/summary>/i);
			if (summaryMatch) {
				summary = summaryMatch[1].trim();
				content = inner.slice(summaryMatch[0].length);
			}
			const trimmed = content.trim();
			const tokens = attributes.type === 'tool_calls' ? [] : this.lexer.blockTokens(trimmed);

			return {
				type: 'details',
				raw,
				text: trimmed,
				summary,
				attributes,
				tokens
			};
		},
		renderer(token: Tokens.Generic) {
			const detail = token as DetailsToken;
			const openAttr = detail.attributes.open ? ' open' : '';
			return `<details${openAttr}><summary>${detail.summary}</summary>${detail.text}</details>`;
		}
	};
}

function underlineExtension() {
	return {
		name: 'underline',
		level: 'inline' as const,
		start(src: string) {
			const idx = src.indexOf('<u>');
			return idx >= 0 ? idx : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): UnderlineToken | undefined {
			const match = src.match(/^<u>([\s\S]+?)<\/u>/i);
			if (!match) return undefined;
			return {
				type: 'underline',
				raw: match[0],
				text: match[1],
				tokens: this.lexer.inlineTokens(match[1])
			};
		},
		renderer(token: Tokens.Generic) {
			return `<u>${(token as UnderlineToken).text}</u>`;
		}
	};
}

// Empêche une ligne suivie de <details ...> d'être interprétée comme un titre Setext.
export function lheadingTokenizer(src: string): Tokens.Heading | false | undefined {
	if (/^[^\n]+\n[ \t]*<details(?:\s|>)/i.test(src)) {
		return undefined;
	}
	return false;
}

export function createDetailsAndUnderlineExtension(): MarkedExtension {
	return {
		extensions: [detailsExtension(), underlineExtension()],
		tokenizer: {
			lheading: lheadingTokenizer
		}
	};
}
