// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, TokenizerThis, Tokens } from 'marked';

export interface CitationToken extends Tokens.Generic {
	type: 'citation';
	raw: string;
	ids: number[];
	citationIdentifiers: string[];
}

const SINGLE_CITATION_GROUP_RE = /\[(?!\^)([0-9]+(?:#[a-zA-Z0-9_.:-]+)?(?:\s*,\s*[0-9]+(?:#[a-zA-Z0-9_.:-]+)?)*)\]/g;
const ADJACENT_CITATIONS_RE =
	/^(?:\[(?!\^)([0-9]+(?:#[a-zA-Z0-9_.:-]+)?(?:\s*,\s*[0-9]+(?:#[a-zA-Z0-9_.:-]+)?)*)\])+/;

function extractCitationRefs(raw: string): { ids: number[]; citationIdentifiers: string[] } {
	const ids: number[] = [];
	const citationIdentifiers: string[] = [];
	SINGLE_CITATION_GROUP_RE.lastIndex = 0;

	let groupMatch: RegExpExecArray | null;
	while ((groupMatch = SINGLE_CITATION_GROUP_RE.exec(raw)) !== null) {
		const parts = groupMatch[1].split(',');
		for (const part of parts) {
			const clean = part.trim();
			if (!clean) continue;
			citationIdentifiers.push(clean);
			const num = Number.parseInt(clean.split('#')[0], 10);
			if (Number.isFinite(num) && !ids.includes(num)) {
				ids.push(num);
			}
		}
	}
	return { ids, citationIdentifiers };
}

export function citationExtension() {
	return {
		name: 'citation',
		level: 'inline' as const,
		start(src: string) {
			const idx = src.search(/\[(?!\^)[0-9]/);
			return idx >= 0 ? idx : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): CitationToken | undefined {
			if (src.startsWith('[^')) return undefined;
			const match = ADJACENT_CITATIONS_RE.exec(src);
			if (!match) return undefined;

			// Ne pas capturer un lien Markdown [1](https://...)
			if (src.charAt(match[0].length) === '(') return undefined;

			const { ids, citationIdentifiers } = extractCitationRefs(match[0]);
			if (ids.length === 0) return undefined;

			return {
				type: 'citation',
				raw: match[0],
				ids,
				citationIdentifiers
			};
		},
		renderer(token: Tokens.Generic) {
			const cit = token as CitationToken;
			return cit.citationIdentifiers.map((id) => `[${id}]`).join('');
		}
	};
}

export function createCitationExtension(): MarkedExtension {
	return {
		extensions: [citationExtension()]
	};
}
