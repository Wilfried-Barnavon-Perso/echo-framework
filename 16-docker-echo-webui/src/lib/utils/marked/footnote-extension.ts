// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, TokenizerThis, Tokens } from 'marked';

export interface FootnoteToken extends Tokens.Generic {
	type: 'footnote';
	raw: string;
	id: string;
	label: string;
}

const FOOTNOTE_RE = /^\[\^([a-zA-Z0-9_-]+)\]/;

export function footnoteExtension() {
	return {
		name: 'footnote',
		level: 'inline' as const,
		start(src: string) {
			const idx = src.indexOf('[^');
			return idx >= 0 ? idx : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): FootnoteToken | undefined {
			const match = FOOTNOTE_RE.exec(src);
			if (!match) return undefined;
			// Écarter les définitions de notes [^id]: ...
			if (src.charAt(match[0].length) === ':') return undefined;
			return {
				type: 'footnote',
				raw: match[0],
				id: match[1],
				label: match[1]
			};
		},
		renderer(token: Tokens.Generic) {
			const note = token as FootnoteToken;
			return `<sup><a href="#fn-${note.id}">[${note.label}]</a></sup>`;
		}
	};
}

export function createFootnoteExtension(): MarkedExtension {
	return {
		extensions: [footnoteExtension()]
	};
}
