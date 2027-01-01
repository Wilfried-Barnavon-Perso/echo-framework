// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, Token, TokenizerThis, Tokens } from 'marked';

export interface ColonFenceToken extends Tokens.Generic {
	type: 'colonFence';
	raw: string;
	fenceType: string;
	attrs: Record<string, string>;
	content: string;
	tokens: Token[];
}

const COLON_FENCE_OPEN_RE = /^(:{3,})([a-zA-Z0-9_-]+)(?:\{([^}]*)\})?[ \t]*\r?\n/;

function parseFenceAttrs(rawAttrs?: string): Record<string, string> {
	const attrs: Record<string, string> = {};
	if (!rawAttrs) return attrs;
	const attrRe = /([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s}]+))/g;
	let match: RegExpExecArray | null;
	while ((match = attrRe.exec(rawAttrs)) !== null) {
		attrs[match[1]] = match[2] ?? match[3] ?? match[4] ?? '';
	}
	return attrs;
}

export function colonFenceExtension() {
	return {
		name: 'colonFence',
		level: 'block' as const,
		start(src: string) {
			const match = src.match(/^:::/m);
			return match ? match.index : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): ColonFenceToken | undefined {
			const openMatch = COLON_FENCE_OPEN_RE.exec(src);
			if (!openMatch) return undefined;

			const fenceMarker = openMatch[1];
			const fenceType = openMatch[2];
			const attrs = parseFenceAttrs(openMatch[3]);
			const closeRe = new RegExp(`^${fenceMarker}[ \\t]*(?:\\r?\\n|$)`, 'gm');
			closeRe.lastIndex = openMatch[0].length;

			const closeMatch = closeRe.exec(src);
			if (!closeMatch) return undefined;

			const content = src.slice(openMatch[0].length, closeMatch.index).trimEnd();
			const raw = src.slice(0, closeMatch.index + closeMatch[0].length);
			const tokens = this.lexer.blockTokens(content);

			return {
				type: 'colonFence',
				raw,
				fenceType,
				attrs,
				content,
				tokens
			};
		},
		renderer(token: Tokens.Generic) {
			const block = token as ColonFenceToken;
			return `<div data-colon-fence="${block.fenceType}">${block.content}</div>`;
		}
	};
}

export function createColonFenceExtension(): MarkedExtension {
	return {
		extensions: [colonFenceExtension()]
	};
}
