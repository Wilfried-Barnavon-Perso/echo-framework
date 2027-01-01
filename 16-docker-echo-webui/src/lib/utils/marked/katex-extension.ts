// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, TokenizerThis, Tokens } from 'marked';

export interface KatexToken extends Tokens.Generic {
	type: 'inlineKatex' | 'blockKatex';
	raw: string;
	text: string;
	displayMode: boolean;
}

const ALLOWED_SURROUNDING_CHARS =
	'\\s?！!.,，。：:;；()（）\\[\\]{}《》「」『』【】""\'\'\\-—–/+=*<>~`';
export const ALLOWED_SURROUNDING_CHARS_REGEX = new RegExp(`[${ALLOWED_SURROUNDING_CHARS}]`, 'u');

const DELIMITER_LIST: ReadonlyArray<{
	left: string;
	right: string;
	display: boolean;
	inline?: boolean;
}> = [
	{ left: '$$', right: '$$', display: true, inline: false },
	{ left: '$', right: '$', display: false, inline: true },
	{ left: '\\pu{', right: '}', display: false, inline: true },
	{ left: '\\ce{', right: '}', display: false, inline: true },
	{ left: '\\(', right: '\\)', display: false, inline: true },
	{ left: '\\[', right: '\\]', display: true, inline: false },
	{ left: '\\begin{equation}', right: '\\end{equation}', display: true, inline: false }
];

const isAllowedBoundary = (src: string, index: number): boolean =>
	index < 0 || index >= src.length || ALLOWED_SURROUNDING_CHARS_REGEX.test(src.charAt(index));

function findClosingDelimiter(src: string, start: number, right: string): number {
	let braceDepth = right === '}' ? 1 : 0;
	for (let i = start; i < src.length; i += 1) {
		if (right !== '}' && src.startsWith(right, i)) {
			return i;
		}
		const ch = src[i];
		if (ch === '\\') {
			i += 1;
			continue;
		}
		if (right === '}') {
			if (ch === '{') braceDepth += 1;
			else if (ch === '}') {
				braceDepth -= 1;
				if (braceDepth === 0) return i;
			}
		}
	}
	return -1;
}

export function tokenizeDisplayMath(src: string): KatexToken | undefined {
	for (const delim of DELIMITER_LIST) {
		if (!delim.display) continue;
		if (!src.startsWith(delim.left)) continue;

		const contentStart = delim.left.length;
		const closeIdx = findClosingDelimiter(src, contentStart, delim.right);
		if (closeIdx === -1) continue;

		const rawEnd = closeIdx + delim.right.length;
		const after = src.slice(rawEnd);
		if (!/^(?:[ \t]*\r?\n|$)/.test(after)) continue;

		const text = src.slice(contentStart, closeIdx).trim();
		if (!text) continue;

		return {
			type: 'blockKatex',
			raw: src.slice(0, rawEnd),
			text,
			displayMode: true
		};
	}
	return undefined;
}

export function inlineKatex() {
	return {
		name: 'inlineKatex',
		level: 'inline' as const,
		start(src: string) {
			let best = -1;
			for (const delim of DELIMITER_LIST) {
				const idx = src.indexOf(delim.left);
				if (idx !== -1 && (best === -1 || idx < best)) {
					best = idx;
				}
			}
			return best >= 0 ? best : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): KatexToken | undefined {
			for (const delim of DELIMITER_LIST) {
				if (!src.startsWith(delim.left)) continue;

				const isDollar = delim.left === '$';
				if (isDollar && src.startsWith('$$')) continue;

				const startIdx = delim.left.length;
				const closeIdx = findClosingDelimiter(src, startIdx, delim.right);
				if (closeIdx === -1) continue;

				const content = src.slice(startIdx, closeIdx);
				if (!content.trim()) continue;
				if (isDollar && (/^\s|\s$/.test(content) || content.includes('\n'))) continue;

				const rawEnd = closeIdx + delim.right.length;
				if (isDollar && !isAllowedBoundary(src, rawEnd)) continue;
				if (isDollar && /^\d[\d.,\s]*$/.test(content.trim())) continue;

				const text =
					delim.left === '\\pu{' || delim.left === '\\ce{'
						? `${delim.left}${content}${delim.right}`
						: content.trim();

				return {
					type: 'inlineKatex',
					raw: src.slice(0, rawEnd),
					text,
					displayMode: delim.display
				};
			}
			return undefined;
		},
		renderer(token: Tokens.Generic) {
			const math = token as KatexToken;
			return math.displayMode ? `$$${math.text}$$` : `$${math.text}$`;
		}
	};
}

export function blockKatex() {
	return {
		name: 'blockKatex',
		level: 'block' as const,
		start(src: string) {
			const match = src.match(/\$\$|\\\[|\\begin\{equation\}/);
			return match ? match.index : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): KatexToken | undefined {
			return tokenizeDisplayMath(src);
		},
		renderer(token: Tokens.Generic) {
			return `$$${(token as KatexToken).text}$$`;
		}
	};
}

export function createKatexExtension(): MarkedExtension {
	return {
		extensions: [blockKatex(), inlineKatex()]
	};
}
